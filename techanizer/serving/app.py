import os
from collections.abc import AsyncIterator
from pathlib import Path

import psycopg
from anyio import to_thread
from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from techanizer.agent.locale import Lang
from techanizer.agent.loop import build_agent, build_prose_agent
from techanizer.serving.api_key import ApiKey
from techanizer.serving.query_log import log_ask
from techanizer.serving.rate_limit import RateLimiter
from techanizer.serving.sse import error_message, sse_event, stream_answer
from techanizer.storage.analytics import corpus_stats

load_dotenv()

url = os.environ.get("DATABASE_URL")

# Served only when the frontend has been built: dist/ is gitignored and CI has
# no node build, so a fresh clone mounts nothing and /health still answers.
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class AskRequest(BaseModel):
    question: str
    lang: Lang = "en"


def _connect() -> psycopg.Connection:
    if not url:
        raise ValueError("DATABASE_URL is not set")
    return psycopg.connect(url)


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


async def _stream(question: str, lang: Lang) -> AsyncIterator[str]:
    conn: psycopg.Connection | None = None
    try:
        conn = await to_thread.run_sync(_connect)
        # AGENT_SQL_MODE=text swaps the canned queries for the guarded
        # free-SELECT tool (text-to-SQL experiment, DECISIONS: agent).
        stage1_agent = build_agent(
            conn=conn, text_sql=os.environ.get("AGENT_SQL_MODE", "canned") == "text"
        )
        prose_agent = build_prose_agent(lang=lang)
        async for frame in stream_answer(stage1_agent, prose_agent, question, lang, conn=conn):
            yield frame
    except Exception as e:
        # Failures before the stream starts (e.g. a DB connect error) reach
        # the log here; failures inside it log in stream_answer.
        log_ask(question, lang, [], "error", error=f"{type(e).__name__}: {error_message(e)}")
        yield sse_event("error", {"message": error_message(e)})
    finally:
        if conn is not None:
            await to_thread.run_sync(conn.close)


def create_app(
    rate_limiter: RateLimiter | None = None,
    api_key: ApiKey | None = None,
) -> FastAPI:
    if rate_limiter is None:
        rate_limiter = RateLimiter(
            max_requests=_int("RATE_LIMIT_MAX", 30),
            window_seconds=_int("RATE_LIMIT_WINDOW_SECONDS", 60),
        )
    # Unset ASK_API_KEY keeps /ask open (dev + CI); set it to gate the endpoint.
    if api_key is None:
        api_key = ApiKey(os.environ.get("ASK_API_KEY") or None)
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # Public corpus counters for the empty state: non-sensitive, so no key or
    # rate limiter (ui_test/BRIEF.md, Phase 2).
    @app.get("/stats")
    def stats():
        with _connect() as conn:
            return corpus_stats(conn)

    @app.get("/ask", dependencies=[Depends(rate_limiter), Depends(api_key)])
    def ask_get(q: str, lang: Lang = "en"):
        return StreamingResponse(_stream(q, lang), media_type="text/event-stream")

    @app.post("/ask", dependencies=[Depends(rate_limiter), Depends(api_key)])
    def ask_post(request: AskRequest):
        return StreamingResponse(
            _stream(request.question, request.lang), media_type="text/event-stream"
        )

    # Mounted last so /health, /ask and the docs routes win; StaticFiles(html=True)
    # serves index.html at "/" for the single-page chat UI. Absent dist/ -> no mount.
    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")

    return app


app = create_app()
