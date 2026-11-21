"""Semantic layer for the text-to-SQL tool: two views + the techanizer_ro role.

The model only ever sees v_roles and v_role_skills — pre-joined, pre-windowed
(the same db_meta gate as analytics.WINDOW_SQL), so a free-text query over the
views cannot touch the extraction tables, embeddings or raw text.
"""

import argparse
import os

import psycopg
from dotenv import load_dotenv

from techanizer.ingestion.retention import WINDOW_DAYS

load_dotenv()

# Same window gate as analytics.WINDOW_SQL: the live DB serves only the rolling
# WINDOW_DAYS, the eval DB serves its whole frozen corpus.
_GATE = (
    "((SELECT role FROM db_meta) <> 'live' "
    f"OR r.posted_at >= now() - make_interval(days => {WINDOW_DAYS}))"
)

VIEW_ROLES_SQL = f"""
CREATE OR REPLACE VIEW v_roles AS
SELECT s.raw_posting_id, s.role_index, r.source, s.company, s.title, s.location,
       s.seniority, s.remote_policy, s.employment_type, s.stack,
       s.salary_min, s.salary_max, s.salary_currency, s.description, r.posted_at
FROM structured_postings s
JOIN raw_postings r ON r.id = s.raw_posting_id
WHERE {_GATE}
"""

VIEW_ROLE_SKILLS_SQL = f"""
CREATE OR REPLACE VIEW v_role_skills AS
SELECT s.raw_posting_id, s.role_index, r.source, s.company, s.title, s.seniority,
       s.remote_policy, s.salary_min, s.salary_max, s.salary_currency, skill
FROM structured_postings s
JOIN raw_postings r ON r.id = s.raw_posting_id
CROSS JOIN LATERAL unnest(s.stack) AS skill
WHERE {_GATE}
"""

# techanizer_ro can SELECT the two views and nothing else. Membership lets the
# app user SET ROLE to it inside a transaction (sql_guard.run_guarded), so
# DB-level enforcement rides the existing connection.
ROLE_SQL = [
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'techanizer_ro') THEN
            CREATE ROLE techanizer_ro NOLOGIN;
        END IF;
    END $$
    """,
    "GRANT USAGE ON SCHEMA public TO techanizer_ro",
    "GRANT SELECT ON v_roles, v_role_skills TO techanizer_ro",
    "GRANT techanizer_ro TO CURRENT_USER",
]


def install(conn) -> None:
    """Input: a connection with DDL rights (the app/owner user).
    Logic: (re)create the two views and ensure techanizer_ro exists, can read
    exactly those views, and that the connect user can SET ROLE to it.
    Idempotent — safe to re-run at deploy; re-running also refreshes the views
    after the underlying tables change.
    Output: None.
    """
    with conn.cursor() as cur:
        cur.execute(VIEW_ROLES_SQL)
        cur.execute(VIEW_ROLE_SKILLS_SQL)
        for stmt in ROLE_SQL:
            cur.execute(stmt)


def main() -> None:
    parser = argparse.ArgumentParser(description="Install the text-to-SQL semantic layer")
    parser.add_argument(
        "--eval",
        action="store_true",
        help="target EVAL_DATABASE_URL instead of DATABASE_URL",
    )
    args = parser.parse_args()
    db_url = os.environ.get("EVAL_DATABASE_URL" if args.eval else "DATABASE_URL")
    if not db_url:
        raise ValueError("set DATABASE_URL (or EVAL_DATABASE_URL with --eval)")
    with psycopg.connect(db_url) as conn:
        install(conn)
        print("semantic layer installed")


if __name__ == "__main__":
    main()
