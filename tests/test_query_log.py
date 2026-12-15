import json

from techanizer.serving.query_log import log_ask


def _read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_log_ask_appends_jsonl(tmp_path, monkeypatch):
    # Input: one answered question with its tool calls. Output: one JSON line
    # per call, fields intact, newest last.
    path = tmp_path / "ask.jsonl"
    monkeypatch.setenv("QUERY_LOG_PATH", str(path))
    log_ask(
        "top skills?",
        "en",
        [{"name": "sql_query", "args": {"query": "skill_frequency"}}],
        "answered",
    )
    log_ask("years of experience?", "en", [], "refused", refused=True)
    log_ask("q", "en", [], "error", error="UsageLimitExceeded: tool call limit exceeded")
    rows = _read(path)
    assert [r["status"] for r in rows] == ["answered", "refused", "error"]
    assert rows[0]["tools"][0]["name"] == "sql_query"
    assert rows[1]["refused"] is True and rows[1]["tools"] == []
    # The error detail is opt-in: present only when passed, so the answered and
    # refused lines stay byte-stable.
    assert "error" not in rows[0] and "error" not in rows[1]
    assert rows[2]["error"] == "UsageLimitExceeded: tool call limit exceeded"
    assert all({"ts", "question", "lang"} <= set(r) for r in rows)


def test_log_ask_timing_and_usage_are_opt_in(tmp_path, monkeypatch):
    # Input: timing and usage passed on one record, omitted on the next.
    # Output: both ride the line when given; without them the line is
    # byte-stable with the pre-timing shape.
    path = tmp_path / "ask.jsonl"
    monkeypatch.setenv("QUERY_LOG_PATH", str(path))
    log_ask(
        "top skills?",
        "en",
        [{"name": "sql", "args": {"query": "SELECT 1"}}],
        "answered",
        timing={"total_ms": 7600, "steps": [{"ms": 3100, "event": "tool_call:sql"}]},
        usage={"stage1": {"requests": 2, "output_tokens": 180}, "prose": None},
    )
    log_ask("q", "en", [], "refused", refused=True)
    rows = _read(path)
    assert rows[0]["timing"]["steps"][0]["ms"] == 3100
    assert rows[0]["usage"]["stage1"]["requests"] == 2
    assert "timing" not in rows[1] and "usage" not in rows[1]


def test_log_ask_truncates_long_error_text(tmp_path, monkeypatch):
    # A verbose exception must not bloat the JSONL line.
    path = tmp_path / "ask.jsonl"
    monkeypatch.setenv("QUERY_LOG_PATH", str(path))
    log_ask("q", "en", [], "error", error="x" * 2000)
    assert len(_read(path)[0]["error"]) == 500


def test_log_ask_creates_parent_dirs(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "dir" / "ask.jsonl"
    monkeypatch.setenv("QUERY_LOG_PATH", str(path))
    log_ask("q", "ru", [], "error")
    assert path.exists()


def test_log_ask_never_raises(tmp_path, monkeypatch):
    # QUERY_LOG_PATH pointing at a directory: the open() fails, and a log write
    # must never fail an answer.
    monkeypatch.setenv("QUERY_LOG_PATH", str(tmp_path))
    log_ask("q", "en", [], "error")
