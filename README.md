# Techanizer

[![CI](https://github.com/IvanWend/techanizer/actions/workflows/ci.yml/badge.svg)](https://github.com/IvanWend/techanizer/actions/workflows/ci.yml)

An applied-AI tech job-market analyst. Techanizer ingests remote technology
vacancies from four heterogeneous boards — Hacker News *Who Is Hiring*, Remotive,
Web3.career, and Habr Career — extracts them into structured, searchable records
with verbatim grounding quotes, and answers free-text questions about the corpus
through a tool-calling agent.

The source is published to read — architecture, models, evals, and the key
engineering decisions with their measured outcomes
(`docs/decisions_card.md`). Running it from source is not supported; the app
is live at [techanizer.tech](https://techanizer.tech).

## Architecture

```mermaid
flowchart LR
    subgraph SRC["Sources"]
        hn["Hacker News (Algolia)"]
        rem["Remotive (API)"]
        w3["Web3.career (API)"]
        hab["Habr Career (API)"]
    end
    subgraph INGEST["Ingestion"]
        raw[("Postgres raw postings<br/>idempotent upsert")]
    end
    subgraph EXTRACT["Extraction"]
        ext["LLM extraction + Pydantic validation<br/>(DeepSeek V4.1 Flash)<br/>→ structured roles + verbatim quotes"]
    end
    subgraph STORE["Storage"]
        db[("Postgres + pgvector<br/>text-embedding-v4 (1024-dim)")]
    end
    subgraph QUERY["Query"]
        sql["SQL analytics<br/>canned queries + guarded text-to-SQL<br/>(AST whitelist, read-only role)"]
        vec["Hybrid search<br/>(pgvector + tsvector, RRF)"]
    end
    subgraph AGENT["Agent"]
        agent["Two-stage agent<br/>(GLM 5.3 → Qwen Flash)<br/>tool-calling → payload → prose"]
    end
    subgraph SERVE["Serving"]
        ui["FastAPI + SSE · MCP server · React UI"]
    end

    hn & rem & w3 & hab --> raw
    raw --> ext
    ext --> db
    db --> sql & vec
    sql & vec --> agent
    agent --> ui
```


## Models

| Stage | Model |
|---|---|
| Extraction | DeepSeek V4.1 Flash |
| Agent stage 1 (tool-calling) | GLM 5.3 |
| Agent stage 2 (prose) | Qwen 3.8 Flash (EN + RU) |
| Embeddings | Qwen3 text-embedding-v4 (1024-dim) |
| Eval judge | GLM 5.3 |


## Evaluation

Evaluations run against a frozen snapshot of the structured
corpus (`evals/snapshots/`), so results are reproducible and independent of the
live board.

| Eval | Metric | Score |
|---|---|---|
| Extraction (40 gold-labeled postings) | micro accuracy, exact-match | 87.3% |
| Grounding audit (16,770 values) | verbatim | 99.6% |
| Agent, canned queries (35 questions × 3 runs) | pass rate | 93% |
| Agent, text-to-SQL (35 questions × 3 runs) | pass rate | 99% |
| Retrieval (12 labeled queries, hybrid RRF) | MRR / precision@10 | 100% / 92% |
| Retrieval, bge-m3 baseline | MRR / precision@10 | 96% / 73% |


## Try it

The project is live at [techanizer.tech](https://techanizer.tech):

```bash
curl https://techanizer.tech/health
curl https://techanizer.tech/stats
curl --get 'https://techanizer.tech/ask' \
  --data-urlencode 'q=What are the top 5 skills in the corpus?' \
  --data-urlencode 'lang=en'
```

## Deployment

The same image runs in production on an Aliyun ECS VM behind Caddy TLS: the
`Dockerfile` (Node build stage + Python runtime) builds one image,
`compose.prod.yml` runs it with db and caddy, and the `Caddyfile` fronts
`techanizer.tech` with automatic HTTPS. The corpus stays fresh without manual
work: ingestion upserts idempotently, a weekly cron on the VM runs
load → extract → embed, and a rolling 90-day window drops expired postings.

The public endpoint is guarded by a rate limit (30 requests/minute), an
optional shared API key, and per-question usage
limits (≤10 model requests, ≤6 tool calls, token caps).

## MCP access

The same three database-backed tools are also exposed through a stdio MCP
server (`techanizer/mcp/`).

## Project layout

```text
techanizer/ingestion/    board clients and loading
techanizer/extraction/   schemas, prompts, normalization, pipeline
techanizer/storage/      SQL analytics, embeddings, hybrid search
techanizer/agent/        tools, schemas, localization, model loop
techanizer/serving/      FastAPI and SSE streaming
techanizer/mcp/          FastMCP server
techanizer/ops/          scheduler and ingestion run log
frontend/                     React/Vite/Tailwind UI
db/schema/                    re-runnable database migrations
tests/                        unit, contract, serving, and integration tests
evals/                        frozen snapshots, gold data, and evaluations
docs/                         published report and decisions card
```

The installable package and its import name are both `techanizer`.

## Scope and limitations

- The corpus focuses on remote technology jobs and is biased toward startup,
  Web3, Hacker News, Remotive, and Habr communities.
- **Salary coverage is low (31%).** Most postings simply do not state pay; the
  agent reports this rather than estimating.
- **Seniority is unknown for 48% of roles** (HN 60%): the extractor reads stated
  levels only and refuses to guess.
- Currencies are kept in their stated currency and never converted.

## Validation

CI enforces ruff, mypy, and the full pytest suite on every push.
