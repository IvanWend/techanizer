import argparse
import asyncio
import os
from decimal import Decimal
from typing import Any, NamedTuple

import psycopg
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from pydantic_ai import Agent

from techanizer.agent.loop import DEFAULT_STAGE1_MODEL
from techanizer.models import resolve_model
from techanizer.storage import analytics
from techanizer.storage.sql_guard import run_guarded

load_dotenv()

DEFAULT_MODEL = DEFAULT_STAGE1_MODEL

SQL_GEN_PROMPT = """You write one read-only PostgreSQL query over a job-market corpus.
Answer the question with a single SELECT statement.

Two views are available (salaries are monthly, in their own currency):
- v_roles: raw_posting_id, role_index, source, company, title, location,
  seniority, remote_policy, employment_type, stack (a skill list), salary_min,
  salary_max, salary_currency, description, posted_at.
- v_role_skills: one row per (role, skill) — raw_posting_id, role_index, source,
  company, title, seniority, remote_policy, salary_min, salary_max,
  salary_currency, skill. Use it only when the question is about skills;
  everything else (per-role counts, salary medians, role/company rankings)
  uses v_roles. Skill rankings: GROUP BY skill, count(*) counts roles,
  count(DISTINCT raw_posting_id) counts postings.

Data conventions:
- values are lowercase: seniority is one of intern, junior, mid, senior, staff+,
  unknown; remote_policy is one of remote, hybrid, onsite, unknown; skills are
  normalized ('python', never 'Python'). Currency codes are uppercase ('USD',
  'RUB', 'EUR'), never lowercase;
- match text case-insensitively: ILIKE, not LIKE;
- PostgreSQL sorts NULLs first on DESC: filter NULLs (WHERE salary_max IS NOT
  NULL) or write NULLS LAST when ranking by a nullable column;
- a null salary_currency means the source never stated one: never compute a
  median across it — keep the row with its count but a NULL median, as
  percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max)
  FILTER (WHERE salary_currency IS NOT NULL);
- when splitting medians by seniority, withhold the median of the 'unknown'
  bucket and of any bucket with fewer than 30 roles:
  CASE WHEN seniority = 'unknown' OR count(*) < 30 THEN NULL
  ELSE percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max) END. Other
  splits report the median next to the count, which shows the sample size.

Rules:
- exactly one SELECT over only these views: no joins, no subqueries, no CTEs,
  no SELECT *;
- allowed functions: count, sum, avg, min, max, CASE, ANY (stack membership),
  percentile_cont(0.5) WITHIN GROUP (ORDER BY x) for medians;
- always ORDER BY the ranking column, breaking ties alphabetically (e.g.
  ORDER BY count DESC, skill); add LIMIT for top-N questions;
- "how many jobs want skill X" means count(DISTINCT raw_posting_id);
- salaries are never converted or rounded; copy them as stored.
"""


class Sql(BaseModel):
    sql: str = Field(description="One SELECT statement in PostgreSQL syntax.")


def build_sql_agent(model: str) -> Agent[None, Sql]:
    return Agent(
        resolve_model(model),
        system_prompt=SQL_GEN_PROMPT,
        output_type=Sql,
        retries=2,
        defer_model_check=True,
    )


# A case is the question and the reference query. For the four canned shapes the
# reference is pinned at runtime to the analytics function it must equal (the
# named queries as regression oracle); the filtered cases have no canned
# counterpart — they are the capability the text tool exists for.
class Case(NamedTuple):
    id: str
    label: str
    question: str
    reference: str
    pin: str | None = None


CASES = [
    Case(
        "q1",
        "top skills by role count (canned shape)",
        "Which skills appear in the most roles? Rank the top 20 skills by role "
        "count, showing the role count for each.",
        "SELECT skill, count(*) AS roles FROM v_role_skills "
        "GROUP BY skill ORDER BY roles DESC, skill LIMIT 20",
        "skill_frequency",
    ),
    Case(
        "q2",
        "salaries by currency (canned shape)",
        "For each currency, how many roles state a salary, and what is the median "
        "monthly maximum salary? Rank by role count.",
        "SELECT salary_currency AS currency, count(*) AS n, "
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max) "
        "FILTER (WHERE salary_currency IS NOT NULL)::int AS median "
        "FROM v_roles WHERE salary_max IS NOT NULL "
        "GROUP BY 1 ORDER BY n DESC, salary_currency",
        "salary_by_currency",
    ),
    Case(
        "q3",
        "median by seniority, USD (canned shape)",
        "Rank seniority levels by median monthly maximum salary for roles paid in "
        "USD; include the role count and how many state a salary.",
        "SELECT seniority, count(*) AS roles, count(salary_max) AS with_salary, "
        "CASE WHEN seniority = 'unknown' OR count(*) < 30 THEN NULL "
        "ELSE percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max)::int END "
        "AS median FROM v_roles WHERE salary_currency = 'USD' "
        "GROUP BY seniority ORDER BY median DESC NULLS LAST, seniority",
        "salary_by_seniority",
    ),
    Case(
        "q4",
        "top RUB salaries (canned shape)",
        "Rank the top 10 roles paid in RUB by monthly maximum salary; show "
        "company, title and salary_max.",
        "SELECT company, title, salary_max FROM v_roles "
        "WHERE salary_currency = 'RUB' AND salary_max IS NOT NULL "
        "ORDER BY salary_max DESC, raw_posting_id, role_index LIMIT 10",
        "top_salaries",
    ),
    Case(
        "q5",
        "top skills for backend roles (filtered — the new capability)",
        "Consider roles with 'backend' in the title. What are the top 5 skills "
        "among them by role count, with the role count for each?",
        "SELECT skill, count(*) AS roles FROM v_role_skills "
        "WHERE title ILIKE '%backend%' "
        "GROUP BY skill ORDER BY roles DESC, skill LIMIT 5",
    ),
    Case(
        "q6",
        "top skills for senior remote roles (filtered)",
        "Rank the top 5 skills among senior remote roles by role count.",
        "SELECT skill, count(*) AS roles FROM v_role_skills "
        "WHERE seniority = 'senior' AND remote_policy = 'remote' "
        "GROUP BY skill ORDER BY roles DESC, skill LIMIT 5",
    ),
    Case(
        "q7",
        "postings wanting Python (single figure)",
        "How many distinct postings want Python in their stack?",
        "SELECT count(DISTINCT raw_posting_id) FROM v_role_skills WHERE skill = 'python'",
    ),
    Case(
        "q8",
        "median max salary + count, remote Python roles (single figure)",
        "What is the median monthly maximum salary for remote roles that want "
        "Python, and how many such roles are there?",
        "SELECT count(*), CASE WHEN count(*) < 30 THEN NULL "
        "ELSE percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max) END "
        "FROM v_roles WHERE remote_policy = 'remote' AND 'python' = ANY(stack)",
    ),
]


def _norm(value: Any) -> Any:
    if isinstance(value, bool | str | None):
        return value
    if isinstance(value, int | float | Decimal):
        f = float(value)
        return int(f) if f.is_integer() else round(f, 6)
    return value


def _tuples(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [tuple(_norm(v) for v in row.values()) for row in rows]


def _canon(rows: list[tuple[Any, ...]]) -> list[list[tuple[str, str]]]:
    # Column-order-insensitive row comparison: the model may select the same
    # columns in a different order than the reference. Canonical form: each
    # row's values as sorted (type, text) pairs (type name keeps 84 from
    # matching "84"), then the rows themselves sorted.
    return sorted(
        [sorted((type(v).__name__, str(v)) for v in row) for row in rows],
    )


def _reference_rows(conn, case: Case) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(case.reference)
        return [tuple(_norm(v) for v in row) for row in cur.fetchall()]


def _pin_rows(conn, pin: str) -> list[tuple[Any, ...]] | None:
    # The canned truth, shaped like the reference rows. A pin mismatch is a bug
    # in the reference SQL (or an analytics change), never the model's fault.
    if pin == "skill_frequency":
        return [(r.skill, r.roles) for r in analytics.skill_frequency(conn, 20)]
    if pin == "salary_by_currency":
        return [(r.currency, r.n, r.median_max_monthly) for r in analytics.salary_by_currency(conn)]
    if pin == "salary_by_seniority":
        return [
            (r.seniority, r.roles, r.with_salary, r.median_max_monthly)
            for r in analytics.salary_by_seniority(conn, "USD")
        ]
    if pin == "top_salaries":
        return [
            (r.company, r.title, r.salary_max)
            for r in analytics.top_salaries(conn, "RUB", limit=20)
            if r.salary_max is not None
        ][:10]
    return None


async def run_case(agent: Agent[None, Sql], conn, case: Case) -> tuple[bool, str]:
    reference = _reference_rows(conn, case)
    if case.pin:
        pinned = _pin_rows(conn, case.pin)
        if pinned is not None and pinned != reference:
            return False, f"reference mismatch vs analytics: {reference!r} != {pinned!r}"
    try:
        result = await agent.run(case.question)
    except Exception as e:
        return False, f"model error: {e}"
    sql = result.output.sql if result.output else ""
    rows = run_guarded(conn, sql)
    if len(rows) == 1 and "error" in rows[0]:
        return False, f"rejected: {rows[0]['error']} | sql: {sql}"
    got = _tuples(rows)
    if _canon(got) == _canon(reference):
        return True, ""
    return False, f"rows differ: got {got!r} vs reference {reference!r} | sql: {sql}"


async def main_async(model: str, runs: int) -> None:
    db_url = os.environ.get("EVAL_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        raise ValueError("set EVAL_DATABASE_URL or DATABASE_URL")
    agent = build_sql_agent(model)
    with psycopg.connect(db_url) as conn:
        n_pass = 0
        n_total = 0
        for case in CASES:
            for _ in range(runs):
                passed, note = await run_case(agent, conn, case)
                n_total += 1
                n_pass += passed
                print(f"[{case.id}] {'PASS' if passed else 'FAIL'} {note}")
        print(f"\ntext-sql oracle: {n_pass}/{n_total}  ({n_pass / n_total:.0%})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Text-to-SQL oracle over the frozen eval DB")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()
    asyncio.run(main_async(args.model, args.runs))


if __name__ == "__main__":
    main()
