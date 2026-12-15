import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import (
    Agent,
    AgentRunResultEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
)
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from techanizer.agent.locale import REFUSAL, Lang
from techanizer.agent.schema import Answer, Payload, Prose, Quote, Table, TableSpec
from techanizer.serving.api_key import ApiKey
from techanizer.serving.app import app, create_app
from techanizer.serving.rate_limit import RateLimiter
from techanizer.serving.sse import log_error_detail, sse_event, stream_answer, summarize_tool_result

# Payload values come from the corpus, not invention: gold_40_candidates.json
# row 1 (hn 48747990, "We The Flywheel") is the posting DECISIONS: schema cites
# for the Agentic Engineer role and its claude code / cursor / aider stack.
_PAYLOAD = Payload(
    tables=[TableSpec(kind="bars", source="skill_frequency", rows=[["claude code", 30]])],
    quotes=[
        Quote(
            id=1,
            company="We The Flywheel",
            title="Agentic Engineer",
            source="hn",
            text="ship real software with AI coding agents",
        )
    ],
    facts=[],
)

_PROSE = Prose(key_finding="Agentic Engineer roles at We The Flywheel lean on claude code [1].")

# The frame stream_answer ships after stage 2 + assemble: prose filled (nothing
# to fill here — no facts), labels attached from the source.
_EXPECTED_ANSWER = Answer(
    key_finding="Agentic Engineer roles at We The Flywheel lean on claude code [1].",
    tables=[Table(kind="bars", title="Most-common skills", headers=[], rows=[["claude code", 30]])],
    quotes=[
        Quote(
            id=1,
            company="We The Flywheel",
            title="Agentic Engineer",
            source="hn",
            text="ship real software with AI coding agents",
        )
    ],
)


_TOOL_CALL_FRAME = 'event: tool_call\ndata: {"name": "vector_search"}\n\n'


@pytest.mark.parametrize(
    ("event", "data", "expected"),
    [
        ("tool_call", {"name": "vector_search"}, _TOOL_CALL_FRAME),
        ("error", {"message": "boom"}, 'event: error\ndata: {"message": "boom"}\n\n'),
    ],
)
def test_sse_event_format(event: str, data: object, expected: str) -> None:
    # json.dumps, not str(): a Python-repr payload (single quotes) is not JSON,
    # and nothing on the browser side of the SSE connection could parse it.
    assert sse_event(event, data) == expected


class _StubEvents:
    # run_stream_events' contract: an async CM handing out the event iterator.
    def __init__(self, events: list[object], exc: Exception | None = None) -> None:
        self._events = events
        self._exc = exc

    async def __aenter__(self) -> AsyncIterator[object]:
        return self._agen()

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def _agen(self) -> AsyncIterator[object]:
        for ev in self._events:
            yield ev
        if self._exc is not None:
            raise self._exc


class _StubStage1Agent:
    # Only the Agent surface stream_answer touches: async CM + run_stream_events.
    def __init__(self, events: list[object], exc: Exception | None = None) -> None:
        self._events = _StubEvents(events, exc)

    async def __aenter__(self) -> "_StubStage1Agent":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    def run_stream_events(
        self,
        _question: str,
        *,
        model_settings: object | None = None,
        usage_limits: object | None = None,
        usage: object | None = None,
    ) -> _StubEvents:
        return self._events


class _StubProseAgent:
    # stream_answer calls run_prose -> prose_agent.run(json, model_settings=...).
    def __init__(self, prose: Prose | None = None) -> None:
        self._prose = prose if prose is not None else _PROSE

    async def run(
        self,
        _prompt: str,
        *,
        model_settings: object | None = None,
        usage_limits: object | None = None,
        usage: object | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(output=self._prose)


def _collect(
    stage1_agent: _StubStage1Agent, prose_agent: _StubProseAgent, question: str, lang: Lang = "en"
) -> list[str]:
    # stream_answer is async but the repo has no pytest-asyncio; drain it with
    # asyncio.run inside a sync test instead.
    async def run() -> list[str]:
        s1 = cast(Agent[None, Payload], stage1_agent)
        p = cast(Agent[None, Prose], prose_agent)
        return [frame async for frame in stream_answer(s1, p, question, lang)]

    return asyncio.run(run())


def _frame_data(frame: str) -> object:
    # A frame is "event: X\ndata: <json>\n\n"; pull the data line back into a dict.
    assert frame.startswith("event: ") and "\ndata: " in frame
    return json.loads(frame.split("data: ", 1)[1].rstrip("\n"))


@pytest.fixture(autouse=True)
def _query_log_tmp(tmp_path, monkeypatch):
    # stream_answer writes the /ask query log on every call; keep test runs out
    # of the repo's logs/ directory.
    monkeypatch.setenv("QUERY_LOG_PATH", str(tmp_path / "ask.jsonl"))


def _read_log() -> list[dict]:
    # Reads back what the autouse fixture's QUERY_LOG_PATH captured.
    path = Path(os.environ["QUERY_LOG_PATH"])
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_stream_answer_maps_events_to_frames() -> None:
    events = [
        FunctionToolCallEvent(
            part=cast(Any, SimpleNamespace(tool_name="vector_search", args={"query": "x"})),
            args_valid=True,
        ),
        AgentRunResultEvent(result=cast(Any, SimpleNamespace(output=_PAYLOAD))),
    ]

    frames = _collect(_StubStage1Agent(events), _StubProseAgent(), "agentic engineer")
    assert len(frames) == 3
    # tool_call is name-only — the UI maps it to a one-line status phrase.
    assert frames[0] == 'event: tool_call\ndata: {"name": "vector_search"}\n\n'
    # The status frame marks the stage-2 prose call, which is silent otherwise.
    assert frames[1] == 'event: status\ndata: {"phase": "prose"}\n\n'
    # The answer frame is the assembled contract (prose filled, labels attached).
    assert _frame_data(frames[2]) == _EXPECTED_ANSWER.model_dump(mode="json")


def test_stream_answer_logs_step_timings() -> None:
    # Input: one tool call, then the prose stage. Output: every step stamped
    # with its ms from arrival, in order, ending in the exit event; both usage
    # counters ride the line (zero here — the stubs never touch them).
    events = [
        FunctionToolCallEvent(
            part=cast(Any, SimpleNamespace(tool_name="sql_query", args={"query": "skill"})),
            args_valid=True,
        ),
        AgentRunResultEvent(result=cast(Any, SimpleNamespace(output=_PAYLOAD))),
    ]
    _collect(_StubStage1Agent(events), _StubProseAgent(), "top skills?")
    [record] = _read_log()
    steps = record["timing"]["steps"]
    assert [s["event"] for s in steps] == ["tool_call:sql_query", "prose", "answer"]
    # Monotonic: a later step never stamps earlier than the one before it.
    assert [s["ms"] for s in steps] == sorted(s["ms"] for s in steps)
    assert record["timing"]["total_ms"] >= steps[-1]["ms"]
    assert record["usage"]["stage1"]["requests"] == 0
    assert record["usage"]["prose"]["requests"] == 0


def test_stream_answer_logs_stage1_spend_on_limit_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Input: a real pydantic-ai agent on the offline TestModel, with the token
    # cap set below what one request costs. Output: the run raises once the
    # request is counted, and the error record carries that spend.
    monkeypatch.setenv("AGENT_TOTAL_TOKENS", "10")
    stage1 = Agent(TestModel(), output_type=Payload, retries=3, defer_model_check=True)
    frames = _collect(cast(Any, stage1), _StubProseAgent(), "q")
    assert len(frames) == 1 and frames[0].startswith("event: error")
    [record] = _read_log()
    assert record["status"] == "error"
    assert "total_tokens_limit" in record["error"]
    assert record["usage"]["stage1"]["requests"] == 1
    assert record["usage"]["stage1"]["input_tokens"] > 0
    # Stage 2 never started, so its counter stays None rather than a zero row.
    assert record["usage"]["prose"] is None
    assert [s["event"] for s in record["timing"]["steps"]] == ["error"]


def test_stream_answer_logs_prose_spend_across_the_limit_retry() -> None:
    # Input: a prose model that runs past the output-token cap on both attempts
    # (13,259 tokens is the real runaway size). Output: the error record counts
    # both attempts, so the retry's spend is visible in the log.
    class RunawayProse:
        async def run(self, _prompt: str, *, usage: RunUsage, **_kwargs: object) -> None:
            usage.incr(RunUsage(requests=1, output_tokens=13259))
            raise UsageLimitExceeded(
                "Exceeded the output_tokens_limit of 10000 (output_tokens=13259)"
            )

    events: list[object] = [AgentRunResultEvent(result=cast(Any, SimpleNamespace(output=_PAYLOAD)))]
    _collect(_StubStage1Agent(events), cast(Any, RunawayProse()), "top skills?")
    [record] = _read_log()
    assert record["status"] == "error"
    assert "output_tokens_limit" in record["error"]
    assert record["usage"]["stage1"]["requests"] == 0
    assert record["usage"]["prose"] == {
        "requests": 2,
        "input_tokens": 0,
        "output_tokens": 26518,
        "details": {},
    }
    assert [s["event"] for s in record["timing"]["steps"]] == ["prose", "error"]


def test_stream_answer_emits_error_frame() -> None:
    stub = _StubStage1Agent([], exc=RuntimeError("boom"))
    assert _collect(stub, _StubProseAgent(), "q") == ['event: error\ndata: {"message": "boom"}\n\n']
    # The class + message ride the query log even though the frame ships only
    # the sanitized message: a failure is diagnosable from ask.jsonl alone.
    [record] = _read_log()
    assert record["status"] == "error"
    assert record["error"] == "RuntimeError: boom"


def test_stream_answer_emits_tool_result() -> None:
    events = [
        FunctionToolCallEvent(
            part=cast(Any, SimpleNamespace(tool_name="vector_search", args={"query": "x"})),
            args_valid=True,
        ),
        FunctionToolResultEvent(
            part=ToolReturnPart(tool_name="vector_search", content=[{"company": "Acme"}]),
        ),
        AgentRunResultEvent(result=cast(Any, SimpleNamespace(output=_PAYLOAD))),
    ]

    frames = _collect(_StubStage1Agent(events), _StubProseAgent(), "mlops engineer")
    assert frames[0] == 'event: tool_call\ndata: {"name": "vector_search"}\n\n'
    expected_result = (
        'event: tool_result\ndata: {"name": "vector_search", '
        '"summary": {"kind": "count", "n": 1}}\n\n'
    )
    assert frames[1] == expected_result
    assert frames[2] == 'event: status\ndata: {"phase": "prose"}\n\n'


def test_summarize_tool_result_shapes() -> None:
    # role_detail found: company + title; miss: none. Lists count their rows.
    assert summarize_tool_result("role_detail", {"company": "Acme", "title": "MLOps"}) == {
        "kind": "company",
        "company": "Acme, MLOps",
    }
    assert summarize_tool_result("role_detail", None) == {"kind": "none"}
    assert summarize_tool_result("vector_search", [{}, {}]) == {"kind": "count", "n": 2}
    assert summarize_tool_result("sql_query", []) == {"kind": "count", "n": 0}


def test_stream_answer_emits_refusal_without_prose() -> None:
    # A refused payload skips stage 2: the single answer frame carries the flag
    # and the localized refusal message, with no tables/quotes and no tool_call.
    events: list[object] = [
        AgentRunResultEvent(result=cast(Any, SimpleNamespace(output=Payload(refused=True)))),
    ]
    frames = _collect(_StubStage1Agent(events), _StubProseAgent(), "years of experience?")
    assert len(frames) == 1
    data = cast(dict, _frame_data(frames[0]))
    assert data["refused"] is True
    assert data["tables"] == [] and data["quotes"] == []
    assert data["key_finding"] == REFUSAL["en"]


def test_stream_answer_hides_usage_limit_url() -> None:
    # The exception appends a pydantic docs URL. The frame the UI renders must
    # not carry it — the card already has a short hint.
    exc = UsageLimitExceeded("The next tool call(s) would exceed the tool_calls_limit of 15")
    frames = _collect(_StubStage1Agent([], exc=exc), _StubProseAgent(), "q")
    assert frames == ['event: error\ndata: {"message": "tool call limit exceeded"}\n\n']
    assert "pydantic.dev" not in frames[0]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        # The log names the specific limit, not the generic frame text, so a
        # request_limit / token-cap hit is distinguishable from a tool-call hit.
        (
            "The next request would exceed the request_limit of 10",
            "The next request would exceed the request_limit of 10",
        ),
        (
            "The next tool call(s) would exceed the tool_calls_limit of 6",
            "The next tool call(s) would exceed the tool_calls_limit of 6",
        ),
        (
            "The next request would exceed the total_tokens_limit of 300000 (total_tokens=300001)",
            "The next request would exceed the total_tokens_limit of 300000 (total_tokens=300001)",
        ),
    ],
)
def test_log_error_detail_names_limit_without_hint(message: str, expected: str) -> None:
    detail = log_error_detail(UsageLimitExceeded(message))
    assert detail == expected
    assert "pydantic.dev" not in detail
    assert "Consider raising" not in detail


def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_stats_is_public(monkeypatch: pytest.MonkeyPatch) -> None:
    # /stats answers even with a key set and a one-request limiter exhausted:
    # the counters are public. corpus_stats/_connect stubbed to stay offline.
    expected = {
        "sources": {"hn": 1234, "remotive": 567},
        "total": 1801,
        "last_ingested_at": "2026-11-30T06:00:00+00:00",
    }
    monkeypatch.setattr("techanizer.serving.app._connect", lambda: nullcontext(None))
    monkeypatch.setattr("techanizer.serving.app.corpus_stats", lambda conn: expected)
    limiter = RateLimiter(max_requests=1, window_seconds=60)
    with TestClient(create_app(rate_limiter=limiter, api_key=ApiKey("secret"))) as client:
        assert client.post("/ask", json={"question": "hi"}).status_code == 401
        response = client.get("/stats")
    assert response.status_code == 200
    assert response.json() == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        # The live VM setting: the guarded free-SELECT tool set.
        ("text", True),
        ("canned", False),
        # Unset keeps canned the default.
        (None, False),
        # The match is exact: a case variant falls back to canned.
        ("TEXT", False),
    ],
)
def test_agent_sql_mode_selects_the_stage1_tool_set(
    mode: str | None, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Input: one /ask request under each AGENT_SQL_MODE value. Output: the flag
    # build_agent receives. The model, the DB and the stream are stubbed, so
    # the suite stays offline; the env is read per request, not at import.
    if mode is None:
        monkeypatch.delenv("AGENT_SQL_MODE", raising=False)
    else:
        monkeypatch.setenv("AGENT_SQL_MODE", mode)
    seen: list[bool] = []
    monkeypatch.setattr(
        "techanizer.serving.app.build_agent",
        lambda *, conn, text_sql: seen.append(text_sql),
    )
    monkeypatch.setattr("techanizer.serving.app.build_prose_agent", lambda *, lang: None)
    monkeypatch.setattr(
        "techanizer.serving.app._connect", lambda: SimpleNamespace(close=lambda: None)
    )

    async def _stub_stream(*_args: object, **_kwargs: object) -> AsyncIterator[str]:
        yield sse_event("answer", {})

    monkeypatch.setattr("techanizer.serving.app.stream_answer", _stub_stream)
    with TestClient(create_app(api_key=ApiKey(None))) as client:
        response = client.post("/ask", json={"question": "top skills?"})
    assert response.status_code == 200
    assert seen == [expected]


def test_ask_requires_query() -> None:
    # Both requests 422 in validation, before the handler opens a DB
    # connection or builds the model, so the suite stays offline. A keyless app
    # keeps the assertion independent of any local ASK_API_KEY.
    with TestClient(create_app(api_key=ApiKey(None))) as client:
        assert client.get("/ask").status_code == 422
        assert client.post("/ask", json={}).status_code == 422


def test_ask_requires_key() -> None:
    with TestClient(create_app(api_key=ApiKey("secret"))) as client:
        # Missing and wrong keys 401 before the handler runs (offline-safe).
        assert client.post("/ask", json={"question": "hi"}).status_code == 401
        wrong = {"Authorization": "Bearer wrong"}
        assert client.post("/ask", json={"question": "hi"}, headers=wrong).status_code == 401
        # A valid key passes auth and reaches validation — still 422, no DB.
        ok = {"Authorization": "Bearer secret"}
        assert client.post("/ask", json={}, headers=ok).status_code == 422
        assert client.get("/ask", headers=ok).status_code == 422


def test_ask_rejects_invalid_lang() -> None:
    # lang is a Literal; an out-of-set value 422s in validation, before the
    # handler opens a DB connection or builds a model.
    with TestClient(create_app(api_key=ApiKey(None))) as client:
        assert client.get("/ask", params={"q": "hi", "lang": "xx"}).status_code == 422
        assert client.post("/ask", json={"question": "hi", "lang": "xx"}).status_code == 422


def test_frontend_mounted_only_when_dist_exists(tmp_path, monkeypatch) -> None:
    # FRONTEND_DIST is read at create_app() time, so a fresh app per case keeps
    # the mount decision isolated from the module-level `app` import.
    monkeypatch.setattr("techanizer.serving.app.FRONTEND_DIST", tmp_path / "missing")
    with TestClient(create_app()) as client:
        assert client.get("/").status_code == 404
        assert client.get("/health").status_code == 200

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>jobs</title>")
    monkeypatch.setattr("techanizer.serving.app.FRONTEND_DIST", dist)
    with TestClient(create_app()) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.text == "<!doctype html><title>jobs</title>"
