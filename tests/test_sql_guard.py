import pytest

from techanizer.storage.sql_guard import GuardError, validate

# Values mirror the query shapes eval_agent and the oracle actually ask for:
# rankings, medians, ANY(stack) membership, CASE-shaped honesty rules.

_ACCEPTED = [
    # plain aggregate ranking
    (
        (
            "SELECT skill, count(*) AS roles FROM v_role_skills "
            "GROUP BY skill ORDER BY roles DESC, skill LIMIT 5"
        ),
        "LIMIT 5",
    ),
    # median with WITHIN GROUP survives regeneration
    (
        (
            "SELECT seniority, percentile_cont(0.5) WITHIN GROUP (ORDER BY salary_max) AS med "
            "FROM v_roles WHERE salary_currency = 'USD' GROUP BY seniority"
        ),
        "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_max)",
    ),
    # stack membership + CASE
    (
        (
            "SELECT count(*) FROM v_roles WHERE 'python' = ANY(stack) "
            "AND CASE WHEN remote_policy = 'remote' THEN 1 ELSE 0 END = 1"
        ),
        "ANY(stack)",
    ),
    # DISTINCT counts and NULL-safe ordering
    (
        "SELECT count(DISTINCT raw_posting_id) FROM v_role_skills WHERE skill = 'python'",
        "COUNT(DISTINCT raw_posting_id)",
    ),
    (
        (
            "SELECT company, title, salary_max FROM v_roles "
            "WHERE salary_currency = 'RUB' ORDER BY salary_max DESC NULLS LAST LIMIT 10"
        ),
        "LIMIT 10",
    ),
    (
        (
            "SELECT company, title, COALESCE(salary_max, salary_min) AS salary "
            "FROM v_roles WHERE salary_currency = 'RUB' "
            "ORDER BY salary_max DESC NULLS LAST LIMIT 10"
        ),
        "COALESCE(salary_max, salary_min)",
    ),
    # uppercase view names still resolve (Postgres folds unquoted identifiers)
    ("SELECT count(*) FROM V_ROLES", "v_roles"),
    # trailing semicolon is fine, LIMIT still forced
    ("SELECT count(*) FROM v_roles;", "LIMIT 50"),
]

# (sql, why) — every class of query the guard must refuse
_REJECTED = [
    ("SELECT * FROM v_roles", "bare star floods the payload"),
    (
        (
            "SELECT a.company FROM v_roles a JOIN v_role_skills b "
            "ON a.raw_posting_id = b.raw_posting_id LIMIT 5"
        ),
        "join",
    ),
    (
        ("SELECT company FROM v_roles WHERE salary_max > (SELECT avg(salary_max) FROM v_roles)"),
        "subquery",
    ),
    ("WITH x AS (SELECT 1 AS n) SELECT n FROM x", "CTE"),
    ("SELECT 1; SELECT 2", "two statements"),
    ("DELETE FROM v_roles", "not a SELECT"),
    ("UPDATE v_roles SET company = 'x'", "not a SELECT"),
    ("INSERT INTO v_roles VALUES (1)", "not a SELECT"),
    ("SELECT pg_sleep(5)", "disallowed function"),
    ("SELECT lower(company) FROM v_roles", "disallowed function"),
    ("SELECT company FROM raw_postings", "table outside the views"),
    ("SELECT company FROM v_roles OFFSET 10", "offset"),
    ("SELECT company FROM v_roles FOR UPDATE", "lock"),
]


@pytest.mark.parametrize(("sql", "expect"), _ACCEPTED)
def test_validate_accepts(sql: str, expect: str) -> None:
    out = validate(sql)
    assert expect.lower() in out.lower()
    # normalization: exactly one statement, no trailing semicolon
    assert ";" not in out


@pytest.mark.parametrize(("sql", "why"), _REJECTED)
def test_validate_rejects(sql: str, why: str) -> None:
    with pytest.raises(GuardError):
        validate(sql)


def test_validate_forces_limit_when_absent() -> None:
    assert "LIMIT 50" in validate("SELECT skill FROM v_role_skills GROUP BY skill")


def test_validate_caps_huge_limit() -> None:
    assert "LIMIT 50" in validate("SELECT skill FROM v_role_skills LIMIT 9999")


def test_validate_caps_zero_limit() -> None:
    assert "LIMIT 50" in validate("SELECT skill FROM v_role_skills LIMIT 0")


def test_validate_keeps_small_limit() -> None:
    assert "LIMIT 5" in validate("SELECT skill FROM v_role_skills LIMIT 5")


def test_guard_error_is_a_value_error() -> None:
    # run_guarded catches GuardError specifically to return it as data; it must
    # stay a ValueError subclass so the except clause stays narrow.
    assert issubclass(GuardError, ValueError)
