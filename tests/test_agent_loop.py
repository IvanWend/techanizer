import asyncio
from types import SimpleNamespace

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded

from techanizer.agent.locale import REFUSAL
from techanizer.agent.loop import (
    DEFAULT_STAGE2_MODEL,
    DEFAULT_STAGE2_RU_MODEL,
    assemble,
    build_agent,
    build_prose_agent,
    compose,
    dedupe_quotes,
    default_stage2_model,
    fill_quote_details,
    finalize_quotes,
    prose_model_settings,
    rewrite_citations,
    run_prose,
)
from techanizer.agent.prompt import SYSTEM_PROMPT
from techanizer.agent.schema import Fact, Payload, Prose, Quote, TableSpec
from techanizer.models import resolve_model


def test_stage1_prompt_does_not_invite_tool_fanout() -> None:
    assert "count the `stack`" not in SYSTEM_PROMPT
    assert "Call vector_search at most once" in SYSTEM_PROMPT
    assert "Call role_detail at most twice" in SYSTEM_PROMPT
    assert "canned analytics" in SYSTEM_PROMPT
    assert "from memory" in SYSTEM_PROMPT
    assert "job-market analyst" in SYSTEM_PROMPT


def test_stage1_prompt_has_refusal_rule() -> None:
    assert "refused=true" in SYSTEM_PROMPT
    assert "Refuse out-of-scope questions" in SYSTEM_PROMPT


def test_build_agent_registers_three_tools() -> None:
    # No DB and no model: build_agent is pure, so a bare object() would
    # AttributeError on any build-time conn use. This also imports loop.py, so a
    # broken import there fails the gate instead of only a manual run.
    agent = build_agent(conn=object())

    # _function_toolset is pydantic-ai's private store of the tools passed to
    # Agent(...); there is no public name-enumeration API, and its .tools dict is
    # keyed by the name the model calls.
    assert set(agent._function_toolset.tools) == {"sql_query", "vector_search", "role_detail"}


def test_build_agent_text_sql_swaps_the_sql_tool() -> None:
    # Same purity: no conn use at build time. text_sql swaps sql_query for the
    # guarded free-SELECT tool; vector_search/role_detail stay.
    agent = build_agent(conn=object(), text_sql=True)
    assert set(agent._function_toolset.tools) == {"sql", "vector_search", "role_detail"}


def test_text_sql_prompt_documents_views_and_honesty_rules() -> None:
    from techanizer.agent.prompt import TEXT_SQL_SYSTEM_PROMPT

    assert "v_roles" in TEXT_SQL_SYSTEM_PROMPT
    assert "v_role_skills" in TEXT_SQL_SYSTEM_PROMPT
    assert "percentile_cont" in TEXT_SQL_SYSTEM_PROMPT
    assert "notes" in TEXT_SQL_SYSTEM_PROMPT
    assert "refused=true" in TEXT_SQL_SYSTEM_PROMPT
    # The evidence rule for entity answers: a sql row can key role_detail, and
    # a named role without a quote is ungrounded (the 96/105 text-suite gap).
    assert "or a sql row" in TEXT_SQL_SYSTEM_PROMPT
    assert "no quote is ungrounded" in TEXT_SQL_SYSTEM_PROMPT
    # canned-only column layouts must not leak into the text prompt
    assert "skill_frequency" not in TEXT_SQL_SYSTEM_PROMPT


def test_build_prose_agent_is_offline_and_has_no_tools() -> None:
    # Both locales default to Qwen, resolved against the China endpoint with a
    # placeholder key, so this builds without ALIBABA_API_KEY (defer/no network).
    agent = build_prose_agent(lang="en")
    assert set(agent._function_toolset.tools) == set()


def test_resolve_model_passes_through_deepseek() -> None:
    # Non-special providers stay a plain string, inferred lazily so no key is used.
    assert resolve_model("deepseek:deepseek-v4-flash") == "deepseek:deepseek-v4-flash"


def test_resolve_model_alibaba_builds_offline() -> None:
    # alibaba:* resolves to a concrete Model bound to the China endpoint, and does
    # so without ALIBABA_API_KEY set (the placeholder key keeps CI network-free).
    from pydantic_ai.models import Model

    assert isinstance(resolve_model("alibaba:qwen3.8-flash"), Model)


def test_prose_model_settings_temperature() -> None:
    # Qwen/DeepSeek pin temperature=0 for determinism.
    assert prose_model_settings("alibaba:qwen3.8-flash").get("temperature") == 0
    assert prose_model_settings("deepseek:deepseek-v4-flash").get("temperature") == 0


def test_default_stage2_model_per_locale() -> None:
    # Both locales run Qwen flash now; the per-locale split is kept so a locale can
    # be repointed at its own model without touching the call sites.
    assert default_stage2_model("ru") == DEFAULT_STAGE2_RU_MODEL == "alibaba:qwen3.8-flash"
    assert default_stage2_model("en") == DEFAULT_STAGE2_MODEL == "alibaba:qwen3.8-flash"


def test_assemble_fills_placeholders_and_attaches_labels() -> None:
    # Values from gold_40_candidates.json row 1 (hn 48747990, We The Flywheel /
    # Agentic Engineer). The prose wording is language-neutral here because
    # translation is stage 2's job — assemble only fills numbers and labels.
    payload = Payload(
        tables=[TableSpec(kind="bars", source="skill_frequency", rows=[["claude code", 1604]])],
        quotes=[
            Quote(
                id=1,
                company="We The Flywheel",
                title="Agentic Engineer",
                source="hn",
                text="ship real software with AI coding agents",
            )
        ],
        facts=[Fact(key="top_skill_roles", value=1604)],
    )
    prose = Prose(key_finding="claude code appears in {top_skill_roles} roles [1].")

    en = assemble(payload, prose, "en")
    ru = assemble(payload, prose, "ru")

    assert en.key_finding == "claude code appears in 1,604 roles [1]."
    assert ru.key_finding == "claude code appears in 1 604 roles [1]."
    assert en.tables[0].title == "Most-common skills"
    assert ru.tables[0].title == "Самые частые навыки"
    assert en.tables[0].headers == []
    assert en.quotes[0].company == "We The Flywheel"


def test_assemble_refusal_returns_localized_message() -> None:
    # A refused payload has no prose to fill and no data to render: key_finding
    # is the code-owned localized refusal, and the flag rides the wire so the
    # frontend/eval can tell a refusal from an empty answer.
    payload = Payload(refused=True)
    prose = Prose(key_finding="ignored")
    en = assemble(payload, prose, "en")
    ru = assemble(payload, prose, "ru")

    assert en.refused is True and ru.refused is True
    assert (en.key_finding, en.tables, en.quotes) == (REFUSAL["en"], [], [])
    assert (ru.key_finding, ru.tables, ru.quotes) == (REFUSAL["ru"], [], [])


def test_compose_skips_prose_on_refusal() -> None:
    # A refused question must not spend a stage-2 request. The prose agent is a
    # stub whose run() raises, so if compose called it the test would blow up.
    class RaisingProse:
        async def run(self, *_args, **_kwargs) -> None:
            raise AssertionError("prose must not run for a refusal")

    answer = asyncio.run(compose(Payload(refused=True), "en", RaisingProse()))  # type: ignore[arg-type]
    assert answer.refused is True
    assert answer.key_finding == REFUSAL["en"]


def test_run_prose_retries_once_on_output_limit_runaway() -> None:
    # A stage-2 runaway past the output-token cap is transient (13k tokens for
    # a one-sentence contract): one fresh run, then the answer ships.
    class RunawayOnce:
        def __init__(self) -> None:
            self.calls = 0

        async def run(self, *_args: object, **_kwargs: object) -> object:
            self.calls += 1
            if self.calls == 1:
                raise UsageLimitExceeded(
                    "Exceeded the output_tokens_limit of 10000 (output_tokens=13259)"
                )
            return SimpleNamespace(output=Prose(key_finding="ok"))

    agent = RunawayOnce()
    prose = asyncio.run(run_prose(Payload(refused=False), agent, "alibaba:qwen3.8-flash"))  # type: ignore[arg-type]
    assert prose.key_finding == "ok"
    assert agent.calls == 2


def test_run_prose_does_not_retry_deterministic_limits() -> None:
    # request_limit/total_tokens overruns don't change on a retry — rerunning
    # them only spends again, so the error surfaces on the first failure.
    class RequestLimited:
        def __init__(self) -> None:
            self.calls = 0

        async def run(self, *_args: object, **_kwargs: object) -> object:
            self.calls += 1
            raise UsageLimitExceeded("Exceeded the request_limit of 10")

    agent = RequestLimited()
    with pytest.raises(UsageLimitExceeded):
        asyncio.run(run_prose(Payload(refused=False), agent, "alibaba:qwen3.8-flash"))  # type: ignore[arg-type]
    assert agent.calls == 1


def test_run_prose_gives_up_after_second_runaway() -> None:
    class AlwaysRunaway:
        def __init__(self) -> None:
            self.calls = 0

        async def run(self, *_args: object, **_kwargs: object) -> object:
            self.calls += 1
            raise UsageLimitExceeded(
                "Exceeded the output_tokens_limit of 10000 (output_tokens=13259)"
            )

    agent = AlwaysRunaway()
    with pytest.raises(UsageLimitExceeded):
        asyncio.run(run_prose(Payload(refused=False), agent, "alibaba:qwen3.8-flash"))  # type: ignore[arg-type]
    assert agent.calls == 2


def test_fill_quote_details_attaches_link_and_description(monkeypatch) -> None:
    # The posting link is code-attached from the (source, company, title) match,
    # never model-copied: a hit fills url + description and returns the role
    # key for the duplicate collapse; a miss (no structured row names that
    # triple) leaves the quote untouched and out of the map — a missing link,
    # not a failed answer.
    from techanizer.storage.role import QuoteLink

    def fake_link(conn, source: str, company: str | None, title: str | None, text: str = ""):
        if (source, company, title) == ("hn", "Acme", "ML"):
            return QuoteLink(42, 0, "https://news.ycombinator.com/item?id=7", "builds models")
        return None

    monkeypatch.setattr("techanizer.storage.role.quote_link", fake_link)
    quotes = [
        Quote(id=1, source="hn", company="Acme", title="ML", text="x"),
        Quote(id=2, source="hn", company="Ghost", title="X", text="y"),
    ]

    keys = fill_quote_details(object(), quotes)

    assert quotes[0].url == "https://news.ycombinator.com/item?id=7"
    assert quotes[0].description == "builds models"
    assert quotes[1].url is None and quotes[1].description is None
    assert keys == {1: (42, 0)}


def test_dedupe_quotes_collapses_same_role_and_renumbers() -> None:
    # The Starbridge shape from the 2026-11-23 probes: two verbatim spans of
    # ONE role (header line + stack line) became two near-identical evidence
    # cards and a [1][2] citation for a single posting.
    quotes = [
        Quote(
            id=1,
            source="hn",
            company="Starbridge",
            title="Senior AI Engineer",
            text="Starbridge | Senior AI Engineer | NYC or Remote | Full-time |",
        ),
        Quote(
            id=2,
            source="hn",
            company="Starbridge",
            title="Senior AI Engineer",
            text="working with models from OpenAI, Anthropic, and Gemini.",
        ),
    ]

    kept, id_map = dedupe_quotes(quotes, {1: (14709, 0), 2: (14709, 0)})

    assert [q.id for q in kept] == [1]
    assert kept[0].text == quotes[0].text
    assert id_map == {1: 1, 2: 1}
    # Pure: the input quotes keep their model-emitted ids.
    assert [q.id for q in quotes] == [1, 2]


def test_dedupe_quotes_keeps_unresolved_quotes_separate() -> None:
    # No role key means no link match; each unresolved quote is its own key so
    # a missing link never collapses two distinct roles into one citation.
    quotes = [Quote(id=1, source="hn", text="a"), Quote(id=2, source="hn", text="b")]

    kept, id_map = dedupe_quotes(quotes, {})

    assert [q.id for q in kept] == [1, 2]
    assert id_map == {1: 1, 2: 2}


def test_rewrite_citations_remaps_and_collapses_adjacent_duplicates() -> None:
    text = "Starbridge hires Senior AI Engineers [1][2] and cites itself again [1]."

    out = rewrite_citations(text, {1: 1, 2: 1})

    assert out == "Starbridge hires Senior AI Engineers [1] and cites itself again [1]."
    # Glued and spaced duplicates both collapse; unknown ids pass through.
    assert rewrite_citations("[3] [3]", {}) == "[3]"
    assert rewrite_citations("sees [9]", {1: 1, 2: 1}) == "sees [9]"


def test_finalize_quotes_collapses_payload_and_rewrites_prose(monkeypatch) -> None:
    # The post-stage-2 pass in one piece: link resolution, same-role collapse,
    # citation rewrite — compose and the SSE stream both go through it.
    from techanizer.storage.role import QuoteLink

    def fake_link(conn, source: str, company: str | None, title: str | None, text: str = ""):
        if (source, company, title) == ("hn", "Starbridge", "Senior AI Engineer"):
            return QuoteLink(14709, 0, "https://news.ycombinator.com/item?id=14709", "AI eng")
        return None

    monkeypatch.setattr("techanizer.storage.role.quote_link", fake_link)
    payload = Payload(
        quotes=[
            Quote(id=1, source="hn", company="Starbridge", title="Senior AI Engineer", text="hdr"),
            Quote(id=2, source="hn", company="Starbridge", title="Senior AI Engineer", text="stk"),
        ]
    )
    prose = Prose(key_finding="Starbridge hires AI engineers [1][2].")

    finalize_quotes(object(), payload, prose)

    assert [q.id for q in payload.quotes] == [1]
    assert payload.quotes[0].url == "https://news.ycombinator.com/item?id=14709"
    assert prose.key_finding == "Starbridge hires AI engineers [1]."


def test_assemble_drops_rows_with_withheld_median() -> None:
    # The "no empty blanks" rule: small-sample buckets and the NULL-currency
    # row keep their NULL median in the tool rows (the gate is analytics law),
    # but a rendered blank cell drops the row — coverage lives in the prose.
    # Row values from the live RUB split (2026-11-23): senior/mid clear the
    # MIN_SAMPLE gate, the rest do not.
    payload = Payload(
        tables=[
            TableSpec(
                kind="table",
                source="salary_by_seniority",
                rows=[
                    ["senior", 44, 264500],
                    ["mid", 48, 188000],
                    ["intern", 11, None],
                    ["junior", 18, None],
                    ["staff+", 10, None],
                    ["unknown", 19, None],
                ],
            ),
            TableSpec(
                kind="table",
                source="salary_by_currency",
                rows=[["USD", 401, 250000], [None, 36, None]],
            ),
            TableSpec(kind="table", source="top_salaries", rows=[["Lucia", "MLOps", None]]),
        ]
    )
    prose = Prose(key_finding="senior is the top median.")

    answer = assemble(payload, prose, "en")

    assert answer.tables[0].rows == [["senior", 44, 264500], ["mid", 48, 188000]]
    assert answer.tables[1].rows == [["USD", 401, 250000]]
    # Only the withheld-median sources filter: top_salaries ranks by what it
    # has (min when max is null), so a null there is not a withheld figure.
    assert answer.tables[2].rows == [["Lucia", "MLOps", None]]


def test_assemble_drops_table_emptied_by_median_filter() -> None:
    # A currency split where no bucket clears MIN_SAMPLE: the table ships
    # nothing rather than headers over blanks, and the prose still answers.
    payload = Payload(
        tables=[TableSpec(kind="table", source="salary_by_seniority", rows=[["intern", 2, None]])]
    )
    prose = Prose(key_finding="too few roles for a median.")

    answer = assemble(payload, prose, "en")

    assert answer.tables == []
