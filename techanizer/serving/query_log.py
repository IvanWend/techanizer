import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from techanizer.agent.locale import Lang

DEFAULT_PATH = Path("logs") / "ask.jsonl"


def log_ask(
    question: str,
    lang: Lang,
    tools: list[dict[str, Any]],
    status: str,
    *,
    refused: bool = False,
    error: str | None = None,
    timing: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    """Persist one /ask interaction as a JSONL line; never raises.

    Input: the question and locale, the tool calls the agent made (name + args,
    in order), the outcome — "answered", "refused" or "error" — and, on error,
    the exception class + message so a failure is diagnosable from the log
    alone (the SSE error frame ships only a sanitized message). `timing` (ms
    per step) and `usage` (cumulative token counts) are opt-in, from
    stream_answer.
    Logic: append one JSON line to QUERY_LOG_PATH (default logs/ask.jsonl),
    creating parent dirs. Best-effort: a log write must never fail an answer,
    so every error is swallowed.
    Output: None.
    """
    record: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "question": question,
        "lang": lang,
        "refused": refused,
        "tools": tools,
        "status": status,
    }
    if error is not None:
        # Truncated so a verbose exception can't bloat the JSONL line.
        record["error"] = error[:500]
    if timing is not None:
        record["timing"] = timing
    if usage is not None:
        record["usage"] = usage
    try:
        path = Path(os.environ.get("QUERY_LOG_PATH") or DEFAULT_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
