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
    rows = _read(path)
    assert [r["status"] for r in rows] == ["answered", "refused"]
    assert rows[0]["tools"][0]["name"] == "sql_query"
    assert rows[1]["refused"] is True and rows[1]["tools"] == []
    assert all({"ts", "question", "lang"} <= set(r) for r in rows)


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
