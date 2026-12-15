import argparse
import asyncio
import json
import logging
import os
import re

import psycopg
from dotenv import load_dotenv
from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tool_manager import ToolManager
from pydantic_ai.usage import RunUsage

from techanizer.agent.limits import model_settings, usage_limits
from techanizer.agent.locale import REFUSAL, TABLE_LABELS, Lang, fill_placeholders
from techanizer.agent.prompt import SYSTEM_PROMPT, TEXT_SQL_SYSTEM_PROMPT, prose_prompt
from techanizer.agent.schema import Answer, Payload, Prose, Quote, Table, TableSpec
from techanizer.agent.tools import (
    make_role_detail,
    make_sql_query,
    make_text_sql,
    make_vector_search,
)
from techanizer.models import resolve_model
from techanizer.storage import role

load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_STAGE1_MODEL = "alibaba:glm-5.3"
DEFAULT_STAGE2_MODEL = "alibaba:qwen3.8-flash"
DEFAULT_STAGE2_RU_MODEL = "alibaba:qwen3.8-flash"


def build_agent(
    model: str = DEFAULT_STAGE1_MODEL,
    conn=None,
    system_prompt: str | None = None,
    text_sql: bool = False,
) -> Agent[None, Payload]:
    # text_sql swaps the canned sql_query for the guarded free-SELECT tool and
    # the prompt that documents it; an explicit system_prompt still wins, for
    # experiments that only vary the prompt.
    if text_sql:
        tools = [make_text_sql(conn), make_vector_search(conn), make_role_detail(conn)]
        default_prompt = TEXT_SQL_SYSTEM_PROMPT
    else:
        tools = [make_sql_query(conn), make_vector_search(conn), make_role_detail(conn)]
        default_prompt = SYSTEM_PROMPT
    return Agent(
        model=resolve_model(model),
        tools=tools,
        system_prompt=system_prompt or default_prompt,
        output_type=Payload,
        retries=3,
        defer_model_check=True,
    )


def prose_model_settings(model: str) -> ModelSettings:
    # All current prose models (Alibaba Qwen flash) accept temperature=0; `model`
    # stays as the hook for a future locale whose model rejects it (Kimi did).
    return model_settings()


def default_stage2_model(lang: Lang) -> str:
    return DEFAULT_STAGE2_RU_MODEL if lang == "ru" else DEFAULT_STAGE2_MODEL


def build_prose_agent(lang: Lang = "en", model: str | None = None) -> Agent[None, Prose]:
    # No tools: stage 2 only writes prose from the stage-1 payload. The payload is
    # passed as a JSON string prompt, matching how the judge runs (no typed deps).
    # retries=2: the flash prose model occasionally writes a literal digit, the
    # Prose validator rejects it, and pydantic-ai's default retry budget of 1
    # turned that flake into a failed answer.
    return Agent(
        model=resolve_model(model or default_stage2_model(lang)),
        system_prompt=prose_prompt(lang),
        output_type=Prose,
        retries=2,
        defer_model_check=True,
    )


async def ask(agent: Agent[None, Payload], question: str) -> AgentRunResult[Payload]:
    with ToolManager.parallel_execution_mode("sequential"):
        return await agent.run(
            user_prompt=question,
            model_settings=model_settings(),
            usage_limits=usage_limits(),
        )


async def run_prose(
    payload: Payload,
    prose_agent: Agent[None, Prose],
    model: str,
    usage: RunUsage | None = None,
) -> Prose:
    # `usage` is a caller-owned counter the run fills in, for the query log.
    prompt = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False)
    result: AgentRunResult[Prose] | None = None
    for attempt in (1, 2):
        try:
            result = await prose_agent.run(
                prompt,
                model_settings=prose_model_settings(model),
                usage_limits=usage_limits(),
                usage=usage,
            )
            break
        except UsageLimitExceeded as exc:
            # The flash prose model sporadically runs away past the output-token
            # cap (13k tokens against a one-sentence contract); a fresh run is
            # the cure. Other limit hits (requests, total tokens) are
            # deterministic — retrying them only spends again.
            if "output_tokens_limit" not in str(exc) or attempt == 2:
                raise
            logger.warning("prose exceeded the output-token limit, retrying once")
    if result is None or result.output is None:
        raise ValueError("prose model returned no output")
    return result.output


def _table(ts: TableSpec, lang: Lang) -> Table:
    if ts.source == "sql":
        # Free-query tables have no code-owned locale labels; the model's
        # English title/headers ship as-is (see schema.TableSource).
        return Table(kind=ts.kind, title=ts.title or "", headers=ts.headers, rows=ts.rows)
    rows = ts.rows
    if ts.source in _WITHHELD_MEDIAN_SOURCES:
        # A null median is a withheld figure (MIN_SAMPLE, "unknown" level, NULL
        # currency) that the prose states as coverage; a rendered blank cell is
        # an "empty blank", so those rows drop out of the assembled table.
        rows = [row for row in rows if row and row[-1] is not None]
    title, headers = TABLE_LABELS[ts.source][lang]
    return Table(kind=ts.kind, title=title, headers=headers, rows=rows)


# Salary splits whose tool rows carry withheld (NULL) medians; see _table.
_WITHHELD_MEDIAN_SOURCES = frozenset({"salary_by_seniority", "salary_by_currency"})


def refusal_answer(lang: Lang) -> Answer:
    # Code-owned and localized: a refusal has no prose to write and no data to
    # render, so the single sentence is the whole answer. `refused` marks it for
    # the frontend and the eval, which grade refusal as the correct outcome.
    return Answer(refused=True, key_finding=REFUSAL[lang], tables=[], quotes=[])


def assemble(payload: Payload, prose: Prose, lang: Lang) -> Answer:
    if payload.refused:
        return refusal_answer(lang)
    return Answer(
        key_finding=fill_placeholders(prose.key_finding, payload.facts, lang),
        # A table emptied by the withheld-median filter ships nothing — the
        # prose carries that coverage, and a headers-only table is another
        # blank.
        tables=[t for t in (_table(ts, lang) for ts in payload.tables) if t.rows],
        quotes=payload.quotes,
    )


def fill_quote_details(conn, quotes: list[Quote]) -> dict[int, tuple[int, int]]:
    """Attach each quote's original posting URL and description in code, resolved
    from the (source, company, title) triple the model copies verbatim — Qwen
    drops optional url/description fields it is told to copy, so the link rides
    the fields the quote already carries. Runs after stage 2 (the prose prompt
    never sees the descriptions) and before assemble; a miss leaves the quote
    as-is — a missing link, never a failed answer. Returns the quote-id ->
    (raw_posting_id, role_index) map the duplicate collapse needs; quotes that
    resolved to nothing are absent from it."""
    keys: dict[int, tuple[int, int]] = {}
    for quote in quotes:
        try:
            link = role.quote_link(conn, quote.source, quote.company, quote.title, quote.text)
        except psycopg.Error:
            # A link lookup must never fail the answer — the tools and prose
            # already succeeded; ship the quote without its link.
            continue
        if link is None:
            continue
        quote.url = link.url
        quote.description = link.description
        keys[quote.id] = (link.raw_posting_id, link.role_index)
    return keys


# A citation marker or a {placeholder} — the two bracket shapes prose may carry.
_CITATION = re.compile(r"\[(\d+)\]")
# Adjacent duplicate citations, glued or spaced: [1][1], [1] [1].
_ADJACENT_CITATION = re.compile(r"(\[\d+\])(\s*\1)+")


def dedupe_quotes(
    quotes: list[Quote], role_keys: dict[int, tuple[int, int]]
) -> tuple[list[Quote], dict[int, int]]:
    """Collapse quotes that resolved to the same role into one citation.

    The model backs one role with several verbatim spans (the header line, the
    stack line), so the answer rendered near-identical evidence cards and cited
    [1][2] for a single posting. The first quote per role key wins; ids
    renumber 1..k and every old id maps to its replacement. A quote that
    resolved to no row is its own key, so a missing link never collapses.
    Input: model-emitted quotes and the id -> role-key map from
    fill_quote_details. Output: (kept quotes with new ids, old-id -> new-id
    map). Pure: the input quotes are not mutated."""
    kept: list[Quote] = []
    id_map: dict[int, int] = {}
    new_id_by_key: dict[tuple[int, int] | tuple[str, int], int] = {}
    for quote in quotes:
        key: tuple[int, int] | tuple[str, int] = role_keys.get(quote.id) or ("unresolved", quote.id)
        if key in new_id_by_key:
            id_map[quote.id] = new_id_by_key[key]
            continue
        new_id = len(kept) + 1
        new_id_by_key[key] = new_id
        id_map[quote.id] = new_id
        kept.append(quote.model_copy(update={"id": new_id}))
    return kept, id_map


def rewrite_citations(text: str, id_map: dict[int, int]) -> str:
    """Remap the prose's [n] markers to the renumbered quotes, collapsing the
    adjacent duplicates the collapse creates ([1][2] citing one role -> [1]).
    Unknown ids pass through unchanged, so prose that cites a quote the model
    dropped still renders (and still fails the eval's dangling check)."""
    substituted = _CITATION.sub(lambda m: f"[{id_map.get(int(m.group(1)), int(m.group(1)))}]", text)
    return _ADJACENT_CITATION.sub(r"\1", substituted)


def finalize_quotes(conn, payload: Payload, prose: Prose) -> None:
    """The post-stage-2 quote pass: link resolution, same-role collapse and
    citation rewrite, in place on the payload/prose pair (see the three
    functions above). One call site per entry point — compose and the SSE
    stream — so the two can never drift apart."""
    role_keys = fill_quote_details(conn, payload.quotes)
    payload.quotes, id_map = dedupe_quotes(payload.quotes, role_keys)
    prose.key_finding = rewrite_citations(prose.key_finding, id_map)


async def compose(
    payload: Payload,
    lang: Lang,
    prose_agent: Agent[None, Prose],
    model: str | None = None,
    conn=None,
) -> Answer:
    if payload.refused:
        # No stage-2 prose call: the refusal message is code-owned, so a refused
        # question must not spend a prose request (or leak unlocalized text).
        return refusal_answer(lang)
    resolved = model or default_stage2_model(lang)
    prose = await run_prose(payload, prose_agent, resolved)
    if conn is not None:
        finalize_quotes(conn, payload, prose)
    return assemble(payload, prose, lang)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Techanizer tech job-market analysis agent")
    parser.add_argument(
        "--question",
        "-q",
        type=str,
        required=True,
        help="The natural language question to ask the agent.",
    )
    parser.add_argument(
        "--model",
        "-m",
        type=str,
        default=DEFAULT_STAGE1_MODEL,
        help="The stage-1 (tool-calling) model string (default: flash version).",
    )
    parser.add_argument(
        "--prose-model",
        type=str,
        default=None,
        help="Override the stage-2 prose model (defaults per locale: RU Kimi, EN DeepSeek).",
    )
    parser.add_argument(
        "--lang",
        type=str,
        choices=["en", "ru"],
        default="en",
        help="Locale for the prose.",
    )
    parser.add_argument(
        "--sql",
        type=str,
        choices=["canned", "text"],
        default="canned",
        help="sql tool: the four canned queries, or guarded free SELECT (text).",
    )
    args = parser.parse_args()

    db_url = os.environ.get("EVAL_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        raise ValueError(
            "Database connection URL missing. Please set EVAL_DATABASE_URL or DATABASE_URL."
        )

    with psycopg.connect(db_url) as conn:
        agent = build_agent(model=args.model, conn=conn, text_sql=args.sql == "text")
        prose_agent = build_prose_agent(lang=args.lang, model=args.prose_model)
        result = await ask(agent, args.question)
        if result.output is None:
            raise ValueError("stage 1 returned no output")
        out = await compose(result.output, args.lang, prose_agent, args.prose_model, conn=conn)
        print(out.key_finding)
        for t in out.tables:
            print(f"[{t.kind}] {t.title}")
            if t.headers:
                print("  ", " | ".join(t.headers))
            for row in t.rows:
                print("  ", " | ".join("—" if c is None else str(c) for c in row))
        for q in out.quotes:
            print(f"[{q.id}] {q.company} — {q.title} ({q.source}): {q.text!r}")

        tool_calls_count = sum(
            1
            for msg in result.all_messages()
            if hasattr(msg, "parts")
            for part in msg.parts
            if isinstance(part, ToolCallPart)
        )

        print(f"Called {tool_calls_count} tools")


if __name__ == "__main__":
    asyncio.run(main())
