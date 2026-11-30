"""AST whitelist for model-written SQL (text-to-SQL, DECISIONS: agent).

The canned-query invariant ("no SQL string ever crosses the model -> DB
boundary") is deliberately relaxed here: the model writes one SELECT, sqlglot
checks its AST against a whitelist — tables, functions, node types — a LIMIT is
forced, and execution happens as `techanizer_ro`, a role that can only SELECT
the two semantic-layer views (see storage.semantic_layer). All three layers
must fail for anything unsafe to run.
"""

from typing import Any

import psycopg
from sqlglot import exp, parse

MAX_LIMIT = 50

ALLOWED_TABLES = frozenset({"v_roles", "v_role_skills"})

# exp.And/Or/Not/Case/If are Func subclasses in sqlglot — logical and CASE
# expressions are whitelisted alongside the aggregates. Anything else (string
# functions, pg_sleep, Anonymous calls) is rejected by omission.
ALLOWED_FUNCS = frozenset(
    {
        "Count",
        "Sum",
        "Avg",
        "Min",
        "Max",
        "PercentileCont",
        "Any",
        "And",
        "Or",
        "Not",
        "Case",
        "If",
        "Coalesce",
    }
)

# Node classes that never appear in a legit corpus question: joins and
# subqueries (the views are pre-joined), CTEs, windows, SELECT * projections,
# INTO/FOR UPDATE table mutations, offsets (LIMIT is capped instead).
DENIED_NODES: tuple[type, ...] = (
    exp.Join,
    exp.Subquery,
    exp.With,
    exp.CTE,
    exp.Lateral,
    exp.Window,
    exp.Offset,
    exp.Into,
    exp.Lock,
    exp.Placeholder,
    exp.Parameter,
)


class GuardError(ValueError):
    """A model query outside the whitelist; the message goes back to the model."""


def _check_limit(stmt: exp.Select) -> exp.Select:
    limit = stmt.args.get("limit")
    if limit is None:
        return stmt.limit(MAX_LIMIT)
    value = limit.expression
    literal = isinstance(value, exp.Literal) and value.is_number
    ok = literal and 1 <= int(str(value.this)) <= MAX_LIMIT
    if not ok:
        # A non-literal or out-of-range LIMIT (0, negative, huge) is clamped,
        # not rejected — the intent is still "top-N", just bounded.
        limit.set("expression", exp.Literal.number(MAX_LIMIT))
    return stmt


def validate(sql: str) -> str:
    """Check one model-written SELECT against the whitelist and force a LIMIT.

    Input: raw SQL text from the stage-1 model.
    Logic: parse with sqlglot (Postgres dialect); require exactly one statement
    that is a plain SELECT; every table must be a semantic-layer view; every
    function call must be whitelisted; no joins, subqueries, CTEs, windows or
    bare SELECT *; a LIMIT of at most MAX_LIMIT is forced. The accepted tree is
    re-generated, so what runs is normalized SQL, not the model's raw string.
    Output: the validated SQL text; raises GuardError on any violation.
    """
    statements = parse(sql, read="postgres")
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise GuardError("write exactly one SELECT statement")
    stmt = statements[0]

    for node in stmt.walk():
        if isinstance(node, DENIED_NODES):
            raise GuardError(f"not allowed: {node.sql(dialect='postgres')}")
        if isinstance(node, exp.Table) and node.name.lower() not in ALLOWED_TABLES:
            raise GuardError(f"unknown table {node.name}: use v_roles or v_role_skills")
        if isinstance(node, exp.Func) and type(node).__name__ not in ALLOWED_FUNCS:
            raise GuardError(f"function not allowed: {node.sql(dialect='postgres')}")

    # A bare SELECT * floods the payload with the description column; a star
    # inside an aggregate (count(*)) is fine — check the star's parent.
    for star in stmt.find_all(exp.Star):
        if not isinstance(star.parent, exp.Func) or type(star.parent).__name__ not in ALLOWED_FUNCS:
            raise GuardError("SELECT * is not allowed — list the columns you need")

    stmt = _check_limit(stmt)
    return stmt.sql(dialect="postgres")


def run_guarded(conn, sql: str) -> list[dict[str, Any]]:
    """Validate, then execute a model query as techanizer_ro.

    Input: the SQL string the model passed to the tool.
    Logic: validate() (raises GuardError -> returned as an error row); inside
    one transaction SET LOCAL ROLE techanizer_ro, EXPLAIN the query (column
    names are not checked by the AST pass, the planner is), then execute it
    and map rows to dicts by column name. Guard and database errors are
    returned as {"error": ...} rows instead of raising, so stage 1 can read
    the message, rewrite the query, and call the tool again.
    Output: list of row dicts, or a one-element error dict.
    """
    try:
        validated = validate(sql)
    except GuardError as e:
        return [{"error": f"invalid query: {e}"}]
    try:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("SET LOCAL ROLE techanizer_ro")
            cur.execute("EXPLAIN " + validated)
            cur.fetchall()
            cur.execute(validated)
            cols = [d.name for d in cur.description or []]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            # On a connection that is already mid-transaction this block is a
            # savepoint, and SET LOCAL outlives a released savepoint — without
            # the reset the caller's next statement would run as ro. Error
            # paths need no reset: the rollback undoes the SET LOCAL.
            cur.execute("RESET ROLE")
            return rows
    except psycopg.Error as e:
        return [{"error": f"database error: {e.diag.message_primary or e}"}]
