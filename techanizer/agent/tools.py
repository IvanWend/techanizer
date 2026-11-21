from collections.abc import Callable
from typing import Any, Literal, assert_never

from techanizer.storage import analytics, role
from techanizer.storage.sql_guard import run_guarded
from techanizer.storage.vector_search import run

# The whitelist is the type: the model can only name one of these four, and
# pydantic-ai rejects anything else before it reaches this function. No SQL
# string ever crosses the model -> DB boundary.
QueryName = Literal["skill_frequency", "salary_by_currency", "salary_by_seniority", "top_salaries"]

_SENIORITY_VALUES = frozenset({"intern", "junior", "mid", "senior", "staff+"})
_REMOTE_VALUES = frozenset({"remote", "hybrid", "onsite"})


def _coerce_filter(value: str | list[str] | None, valid: frozenset[str]) -> list[str] | None:
    # Tool-callers (Qwen especially) sometimes send a bare string instead of a
    # list, or an out-of-vocabulary value. Accept both shapes and drop anything
    # not in the enum, so a malformed filter degrades to "no filter" (None) rather
    # than failing pydantic-ai validation and burning the tool's single retry.
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    kept = [v for v in items if v in valid]
    return kept or None


def make_sql_query(conn) -> Callable[..., list[dict[str, Any]]]:
    # Closure, not a conn param: a conn in the signature would leak into the tool
    # schema the model sees. The build is pure (no conn use) — the contract test
    # passes a dummy object to prove it.
    def sql_query(
        query: QueryName,
        *,
        limit: int = 20,
        currency: str = "USD",
    ) -> list[dict[str, Any]]:
        """Answer a canned analytics question over the structured corpus.

        Median figures are monthly medians of salary_max, in the currency's own
        units (RUB rows read ~10^4, USD ~10^5 — never mix them). A null currency
        means the source never stated one: salary_by_currency withholds its median,
        and a salary_by_seniority split filters to the named currency and drops
        those roles entirely — never impute a currency to recover them.
        Report postings, not roles, when asked how many jobs want a skill.
        top_salaries ranks individual roles by salary_max, falling back to
        salary_min when max is null, ties broken by posting id — use it for
        "highest / best-paid" questions; vector_search ranks by similarity and
        cannot rank by salary. It filters to the named currency: pass the
        currency the question implies (e.g. RUB for Russia).

        Args:
            query: Which of the four hand-written analytics shapes to run.
            limit: Top-N rows returned, used by skill_frequency and top_salaries.
            currency: Currency for the salary splits and ranking, used by
                salary_by_seniority and top_salaries.
        """
        if query == "skill_frequency":
            return [r._asdict() for r in analytics.skill_frequency(conn, limit)]
        if query == "salary_by_currency":
            return [r._asdict() for r in analytics.salary_by_currency(conn)]
        if query == "salary_by_seniority":
            return [r._asdict() for r in analytics.salary_by_seniority(conn, currency)]
        if query == "top_salaries":
            return [r._asdict() for r in analytics.top_salaries(conn, currency, limit)]
        assert_never(query)

    return sql_query


def make_text_sql(conn) -> Callable[..., list[dict[str, Any]]]:
    # The text-to-SQL experiment (reviewer 2026-11-21): the model writes one
    # SELECT, the sqlglot whitelist + forced LIMIT + techanizer_ro role keep it
    # read-only and view-scoped (see storage.sql_guard). Same closure pattern
    # as make_sql_query — the build stays pure.
    def sql(query: str) -> list[dict[str, Any]]:
        """Run one read-only SELECT over the job-posting corpus.

        Salaries are monthly, in their own currency, never converted. A null
        salary_currency means the source never stated one — never impute a
        currency to recover those roles. Report postings
        (count(DISTINCT raw_posting_id)), not roles, when asked how many jobs
        want a skill. vector_search cannot rank or aggregate — ranking and
        aggregates belong here.

        Two views are available:
        - v_roles: one row per role — raw_posting_id, role_index, source, company,
          title, location, seniority, remote_policy, employment_type, stack (a
          skill list), salary_min, salary_max, salary_currency, description,
          posted_at.
        - v_role_skills: one row per (role, skill) — raw_posting_id, role_index,
          source, company, title, seniority, remote_policy, salary_min,
          salary_max, salary_currency, skill. Use it only when the question is
          about skills; everything else (per-role counts, salary medians, role
          or company rankings) uses v_roles. Skill rankings go here: GROUP BY
          skill, count(*) counts roles, count(DISTINCT raw_posting_id) postings.

        Data conventions: values are lowercase — seniority is one of intern,
        junior, mid, senior, staff+, unknown; remote_policy one of remote,
        hybrid, onsite, unknown; skills normalized ('python', not 'Python').
        PostgreSQL sorts nulls first on DESC: filter nulls (WHERE salary_max IS
        NOT NULL) or write NULLS LAST when ranking a nullable column.

        Query rules (violations return {"error": ...} — read it, rewrite, retry):
        - exactly one SELECT, over only these two views; no joins, subqueries,
          CTEs or SELECT *;
        - allowed functions: count, sum, avg, min, max, CASE, ANY (stack
          membership, e.g. 'python' = ANY(stack)), COALESCE, and medians as
          percentile_cont(0.5) WITHIN GROUP (ORDER BY x);
        - a median over fewer than 30 rows is noise: report the count and say
          the sample is too small instead of crowning the bucket;
        - rank salaries by COALESCE(salary_max, salary_min) DESC,
          raw_posting_id, role_index — a stated floor ranks at its figure, and
          the id tie-break makes "the highest" one stable row, not a random
          pick among ties; do not filter max-null rows for that ranking;
        - a role "has a stated salary" when salary_max is not null; count
          stated salaries over v_roles, not v_role_skills;
        - always ORDER BY the ranking column, ties broken alphabetically; LIMIT
          is forced at 50, so ask for the top N the question needs;
        - match text with ILIKE (case-insensitive), never LIKE;
        - zero rows for a question the corpus clearly can answer means a value
          didn't match the conventions above (case, currency code, exact skill)
          — rewrite the query and call again.

        Args:
            query: A single SELECT statement in PostgreSQL syntax.
        """
        return run_guarded(conn, query)

    return sql


def make_vector_search(conn) -> Callable[..., list[dict[str, Any]]]:
    # Closure, not a conn param: a conn in the signature would leak into the tool
    # schema the model sees. The build is pure (no conn use) — the contract test
    # passes a dummy object to prove it.
    def vector_search(
        query: str,
        *,
        limit: int = 10,
        seniority: str | list[str] | None = None,
        remote: str | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Search roles by semantic and exact-keyword match to a query.

        Hits are ranked by a hybrid of semantic similarity and exact-token
        match; `similarity` is the dense cosine score (higher = closer, max
        1.0). Salary figures are monthly in their source currency, never
        converted. `stack` is a list of skills. Report similarity when asked
        which jobs are closest.

        Args:
            query: Free-text query, embedded and matched against role text.
            limit: Maximum number of hits to return.
            seniority: Restrict to these levels — intern, junior, mid, senior,
                staff+ (a single value or a list); omit to search all.
            remote: Restrict to these policies — remote, hybrid, onsite (a single
                value or a list); omit to search all.
        """
        hits = run(
            conn,
            query,
            limit=limit,
            seniority=_coerce_filter(seniority, _SENIORITY_VALUES),
            remote=_coerce_filter(remote, _REMOTE_VALUES),
        )
        return [r._asdict() for r in hits]

    return vector_search


def make_role_detail(conn) -> Callable[..., dict[str, Any] | None]:
    # Closure, not a conn param: a conn in the signature would leak into the tool
    # schema the model sees. The build is pure (no conn use) — the contract test
    # passes a dummy object to prove it.
    def role_detail(raw_posting_id: int, role_index: int) -> dict[str, Any] | None:
        """Fetch one role's full record by key.

        The key (raw_posting_id, role_index) comes from a vector_search hit, not
        the internal `id` column. `source_quotes` holds the verbatim text grounding
        each field; `url` is the read-only link to the original posting; and
        `description` is the role's own text. Salary figures are monthly in the
        role's own currency, never converted.

        Args:
            raw_posting_id: The posting id, as returned by a vector_search hit.
            role_index: Which role within that posting.
        """
        hit = role.role_detail(conn, raw_posting_id, role_index)
        return hit._asdict() if hit is not None else None

    return role_detail
