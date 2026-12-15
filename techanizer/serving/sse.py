import json
import time
from collections.abc import AsyncIterator
from typing import Any

from pydantic_ai import (
    Agent,
    AgentRunResultEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
)
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.tool_manager import ToolManager
from pydantic_ai.usage import RunUsage

from techanizer.agent.limits import model_settings, usage_limits
from techanizer.agent.locale import Lang
from techanizer.agent.loop import (
    assemble,
    default_stage2_model,
    finalize_quotes,
    refusal_answer,
    run_prose,
)
from techanizer.agent.schema import Payload, Prose
from techanizer.serving.query_log import log_ask


def sse_event(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def error_message(exc: BaseException) -> str:
    # UsageLimitExceeded appends a pydantic docs URL. The UI already shows a
    # short hint; the frame must not ship the URL or the raw limit dump.
    if isinstance(exc, UsageLimitExceeded):
        return "tool call limit exceeded"
    return str(exc)


def log_error_detail(exc: BaseException) -> str:
    # The frame stays generic, but the log must name WHICH limit fired:
    # str(UsageLimitExceeded) is "<limit clause>. Consider raising the limit,
    # ... <docs url>". Keep the clause, drop the hint/URL. Without this every
    # limit hit logs as "tool call limit exceeded" and the real cause
    # (request_limit, token caps) is invisible (DECISIONS: Serving).
    if isinstance(exc, UsageLimitExceeded):
        return str(exc).split(". Consider raising")[0]
    return str(exc)


def summarize_tool_result(name: str, content: object) -> dict[str, object]:
    # A per-call result summary, shipped so the UI can show what each tool call
    # produced, not just its name. Structured (not prose) so the browser localizes
    # the count and the company stays a proper noun. `content` is the tool's raw
    # return value: a list of dicts for sql_query/vector_search, a dict (or None)
    # for role_detail.
    if name == "role_detail":
        if isinstance(content, dict):
            parts = [p for p in (content.get("company"), content.get("title")) if p]
            return {"kind": "company", "company": ", ".join(parts) or "posting"}
        return {"kind": "none"}
    if isinstance(content, list):
        return {"kind": "count", "n": len(content)}
    return {"kind": "none"}


def _usage(usage: RunUsage | None) -> dict[str, object] | None:
    # Cumulative over the run, not per request: pydantic-ai 2.24 ships no
    # per-request usage on its events. `details` carries the provider's extras
    # (reasoning tokens), which is what tells a slow request's thinking from
    # its output.
    if usage is None:
        return None
    return {
        "requests": usage.requests,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "details": usage.details,
    }


async def stream_answer(
    stage1_agent: Agent[None, Payload],
    prose_agent: Agent[None, Prose],
    question: str,
    lang: Lang,
    conn=None,
) -> AsyncIterator[str]:
    # Query log: tool calls collected in order, one record per exit — the real
    # traffic the agent eval will grow from (see docs/PLAN.md Then-1b). Each
    # event also stamps its ms from arrival, so a slow answer names the step.
    calls: list[dict[str, object]] = []
    steps: list[dict[str, object]] = []
    t0 = time.monotonic()
    # Caller-owned counters the runs fill in, so a limit hit mid-run still
    # logs what was spent.
    stage1_usage = RunUsage()
    prose_usage = RunUsage()
    prose_started = False

    def mark(event: str) -> None:
        steps.append({"ms": round((time.monotonic() - t0) * 1000), "event": event})

    def log(status: str, **extra: Any) -> None:
        log_ask(
            question,
            lang,
            calls,
            status,
            timing={"total_ms": round((time.monotonic() - t0) * 1000), "steps": steps},
            usage={
                "stage1": _usage(stage1_usage),
                "prose": _usage(prose_usage) if prose_started else None,
            },
            **extra,
        )

    with ToolManager.parallel_execution_mode("sequential"):
        async with stage1_agent:
            try:
                async with stage1_agent.run_stream_events(
                    question,
                    model_settings=model_settings(),
                    usage_limits=usage_limits(),
                    usage=stage1_usage,
                ) as events:
                    async for ev in events:
                        if isinstance(ev, FunctionToolCallEvent):
                            # Name only: the UI maps it to a one-line status
                            # phrase — the tool's output is never shipped.
                            calls.append({"name": ev.part.tool_name, "args": ev.part.args})
                            mark(f"tool_call:{ev.part.tool_name}")
                            yield sse_event("tool_call", {"name": ev.part.tool_name})
                        elif isinstance(ev, FunctionToolResultEvent) and isinstance(
                            ev.part, ToolReturnPart
                        ):
                            # The result summary lets the UI show "what just
                            # happened" next to each tool call, not just its name.
                            mark(f"tool_result:{ev.part.tool_name}")
                            yield sse_event(
                                "tool_result",
                                {
                                    "name": ev.part.tool_name,
                                    "summary": summarize_tool_result(
                                        ev.part.tool_name, ev.part.content
                                    ),
                                },
                            )
                        elif isinstance(ev, AgentRunResultEvent):
                            payload = ev.result.output
                            if payload is None:
                                mark("error")
                                log("error", error="no output from stage 1")
                                yield sse_event("error", {"message": "no output"})
                                return
                            if payload.refused:
                                # No stage-2 prose for a refusal: the message is
                                # code-owned and localized, nothing to compose.
                                mark("refused")
                                log("refused", refused=True)
                                yield sse_event(
                                    "answer", refusal_answer(lang).model_dump(mode="json")
                                )
                                return
                            # Stage 2 is a silent multi-second call otherwise —
                            # tell the UI the tools are done and prose is writing.
                            mark("prose")
                            prose_started = True
                            yield sse_event("status", {"phase": "prose"})
                            prose = await run_prose(
                                payload,
                                prose_agent,
                                default_stage2_model(lang),
                                usage=prose_usage,
                            )
                            # Attach posting links after stage 2, collapse
                            # same-role quotes and renumber the citations
                            # (see loop.finalize_quotes): the link cannot be
                            # dropped by the model and one role is one card.
                            if conn is not None:
                                finalize_quotes(conn, payload, prose)
                            answer = assemble(payload, prose, lang)
                            # Log before yielding: a client disconnect mid-frame
                            # must not lose the record.
                            mark("answer")
                            log("answered")
                            yield sse_event("answer", answer.model_dump(mode="json"))
            except Exception as e:
                # The error text rides the log, not the frame: the UI stays
                # sanitized, ask.jsonl keeps the class + message so a failure
                # like the rare usage-limit hit is diagnosable after the fact.
                mark("error")
                log("error", error=f"{type(e).__name__}: {log_error_detail(e)}")
                yield sse_event("error", {"message": error_message(e)})
                return
