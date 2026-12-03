# Decisions Card

A public digest of the engineering decision log behind Techanizer. The full
log — 800+ lines of dated entries covering every dead end, rollback and
trade-off — is kept privately; this card carries the decisions that shaped
the architecture, each with its measured outcome.

## Grounding by contract, not by hope

**Decision.** LLM extraction may only fill a structured field if it also
copies a *verbatim quote* from the source posting backing that value; agent
answers cite those quotes inline.

**Why.** Extraction models invent plausible values. A quote makes every
salary, seniority and skill auditable against the raw posting — a wrong value
is detectable, not just plausible.

**Outcome.** 99.6% of 16,770 audited values verbatim (0.4% misses: 52 stitched
descriptions, 22 near-verbatim Habr titles); 87.3% micro accuracy against 40
hand-labeled gold postings.

## The eval suite gates every change

**Decision.** No prompt, contract or model change ships without the agent
suite: 35 questions × 3 runs (105 graded rows) against a frozen, byte-identical
corpus snapshot — reproducible and independent of the live boards.

**Why.** Prompt tweaks are probabilistic. Only an adversarial suite catches
regressions — including classes the passing runs never exercise: prompt
injection via posting text, refusal correctness, dangling citations, and
EN/RU parity on the same question.

```mermaid
flowchart LR
    g["35 gold questions × 3 runs"] --> ag["Agent"]
    ag --> det["Deterministic graders<br/>row-exact tables, facts, citations"]
    ag --> jud["LLM judge<br/>directness, completeness, grounding"]
    ag --> safe["Safety & parity<br/>injection, refusal, EN/RU"]
    det & jud & safe --> rep["105 graded rows<br/>pass rate + failure classes"]
```

**Outcome.** 93% pass rate (98/105) in the default mode; 336 automated tests
in CI; two vendor serving-behavior regressions were caught by the suite, not
by users.

## Two-stage agent, one language-neutral payload

**Decision.** Stage 1 (GLM 5.3) tool-calls and emits only data — a
language-neutral JSON payload of tables, quotes and facts. Stage 2 (Qwen
Flash) writes the one-sentence answer, in the question's language, from that
payload. Code assembles the final answer.

**Why.** One question in two languages must yield byte-identical tables —
impossible while one model writes prose *and* data in the question's
language. Splitting also hardens facts: the prose model may only reference
numbers via `{fact_key}` placeholders — a Pydantic validator rejects any
literal digit — so the prose cannot state a figure the tools did not return.

```mermaid
flowchart LR
    q["Question (EN / RU)"] --> s1["Stage 1 — GLM 5.3<br/>SQL · vector search · role detail"]
    s1 --> p["Language-neutral payload<br/>tables · quotes · facts"]
    p --> s2["Stage 2 — Qwen Flash<br/>one sentence, placeholders only"]
    s2 --> fix["Code-owned pass<br/>quote dedupe · link resolve · citation rewrite"]
    fix --> a["Answer<br/>prose + tables + evidence cards"]
```

**Outcome.** Cross-language parity is graded in-suite and clean; table
labels and number formatting are locale-owned by code, not by the model.

## Promotion is measured in production, not only in the eval

**Decision.** Guarded free-form SQL (AST whitelist, read-only role, forced
LIMIT) beat the canned queries on the suite — so it flipped to default. One
day later it was rolled back.

```mermaid
sequenceDiagram
    participant E as Eval suite
    participant P as Production
    E->>E: free SELECT scores 104/105 (canned: 98/105)
    E->>P: promote behind AGENT_SQL_MODE=text
    P->>P: live latency 70s-4min per question
    P->>E: same-day rollback to canned queries
```

**Why.** The eval measures correctness, not serving quality. A flip is
earned on the suite and kept on prod metrics; latency and token-budget
overruns are failure modes the suite cannot see. Canned queries remain the
default; free SELECT stays behind a flag until it earns a re-flip.

## Hybrid retrieval over dense-only

**Decision.** Vector search is two legs — dense (text-embedding-v4) plus a
lexical tsvector leg — fused by reciprocal-rank fusion (k=60).

**Why.** Dense embeddings miss exact skill tokens ("kafka") that lexical
search trivially catches; fusing both beats either alone. The lexical leg is
shaped by two Postgres realities: the `stack` column is trigger-maintained
(array functions are STABLE, not IMMUTABLE, so it can't be a generated
column), and the tsquery is OR'd (the default AND's the words).

| Config | MRR | precision@10 |
|---|---|---|
| Hybrid dense + lexical, RRF (ships) | 100% | 92% |
| bge-m3 dense baseline | 96% | 73% |

## Deterministic guards where models flake

Each guard below replaced a probabilistic prompt instruction with code:

- **One role, one evidence card** — quotes resolving to the same role
  collapse; citations renumber.
- **A NULL median is withheld, not zero** — unrankable salary buckets drop
  out of tables instead of being crowned "highest".
- **Refusals are code-owned** — out-of-scope questions get a localized,
  code-generated answer; no prose request is spent and nothing leaks.
- **Quote count follows question shape** — "find one posting" renders one
  evidence card, not every candidate the model inspected.
- **Renderer caps** — ≤10 table rows, ≤5 evidence cards, ≤8 skill chips,
  enforced in the UI regardless of what the model emits.

## Operations

- **Idempotent ingestion** — board fetches upsert; re-runs and weekly cron
  (load → extract → embed) are safe and cheap (new postings only).
- **Rolling 90-day window** — the corpus never goes stale.
- **One image** — Node build stage + Python runtime, behind Caddy TLS.
- **Same three tools, two surfaces** — the FastAPI agent and a stdio MCP
  server share the database-backed tools.
