import { useEffect, useRef, useState } from 'react'
import { Icon } from './Icon'
import { ContractAnswer } from './contract'
import { streamAnswer, type StreamEvent, type ToolResultSummary } from '../lib/sse'
import { statusFor } from '../lib/status'
import { ui, questions, sourceCodes, sourceNames, type Lang } from '../lib/i18n'
import type { Answer, CorpusStats } from '../lib/types'

function fmtCount(n: number, lang: Lang): string {
  return new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US').format(n)
}

// UsageLimitExceeded's message includes a pydantic docs URL. The card already
// shows errorHint; don't also print the raw dump. Matches the sanitized frame
// and a stale server that still sends the URL.
function showRawError(message: string): boolean {
  return !/tool_calls_limit|tool call limit exceeded|UsageLimitExceeded|ai\.pydantic\.dev/i.test(
    message,
  )
}

type Step = { name: string; summary: ToolResultSummary | null }

function toolSummary(summary: ToolResultSummary, t: typeof ui.en): string {
  if (summary.kind === 'count') return t.results(summary.n)
  if (summary.kind === 'company') return summary.company
  return t.noMatch
}

// The per-call trace: one line per tool call, a pulse while unresolved and a
// check + result summary once its tool_result arrives. Shows the REAL tool name
// (vector_search / sql_query / role_detail), not a euphemism. `card` is the
// finished-answer layout (check icon + name row); the default is the live
// streaming pane (centered, single mono line).
function TraceList({
  steps,
  lang,
  centered = false,
  card = false,
}: {
  steps: Step[]
  lang: Lang
  centered?: boolean
  card?: boolean
}) {
  const t = ui[lang]
  if (card) {
    return (
      <ol className="flex flex-col gap-3">
        {steps.map((step, i) => (
          <li key={i} className="grid grid-cols-[18px_1fr] items-start gap-3">
            {step.summary === null ? (
              <span className="mt-1 h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--accent)]" />
            ) : (
              <span className="text-[var(--accent-text)]">
                <Icon name="check" size={18} />
              </span>
            )}
            <div className="min-w-0">
              <div className="font-mono text-[11px] text-[var(--text-secondary)]">{step.name}</div>
              {step.summary !== null && (
                <div className="mt-0.5 text-[11px] text-[var(--text-faint)]">
                  {toolSummary(step.summary, t)}
                </div>
              )}
            </div>
          </li>
        ))}
      </ol>
    )
  }
  return (
    <ol className={`space-y-1.5 ${centered ? 'flex flex-col items-center' : ''}`}>
      {steps.map((step, i) => (
        <li
          key={i}
          className={`flex items-center gap-2 font-mono text-[11px] text-[var(--text-secondary)] ${
            centered ? 'justify-center' : ''
          }`}
        >
          {step.summary === null ? (
            <span className="h-1 w-1 animate-pulse rounded-full bg-[var(--accent)]" />
          ) : (
            <span className="text-[var(--accent-text)]">✓</span>
          )}
          <span>{step.name}</span>
          {step.summary !== null && (
            <span className="text-[var(--text-faint)]">· {toolSummary(step.summary, t)}</span>
          )}
        </li>
      ))}
    </ol>
  )
}

export function Analysis({ lang }: { lang: Lang }) {
  const t = ui[lang]
  const [query, setQuery] = useState(t.defaultQuery)
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [status, setStatus] = useState<string | null>(null)
  const [steps, setSteps] = useState<Step[]>([])
  const [error, setError] = useState<string | null>(null)
  const [streaming, setStreaming] = useState(false)
  const [railOpen, setRailOpen] = useState(true)
  const [lastRun, setLastRun] = useState<string | null>(null)
  const [stats, setStats] = useState<CorpusStats | null>(null)
  // Phase gate for the composer: on the empty landing page it sits inside the
  // hero, otherwise it docks to the bottom of the pane.
  const empty = !streaming && answer === null && error === null
  const controllerRef = useRef<AbortController | null>(null)
  const previousLang = useRef(lang)

  // Corpus counters for the empty state; a failure just leaves the pulsing
  // placeholders in place.
  useEffect(() => {
    let alive = true
    fetch('/stats')
      .then((r) => (r.ok ? r.json() : null))
      .then((data: CorpusStats | null) => {
        if (alive && data && typeof data.total === 'number') setStats(data)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])

  // Keep the pre-filled default query in sync when the language toggles, but
  // only if the user hasn't typed their own question.
  useEffect(() => {
    const old = previousLang.current
    setQuery((current) => {
      if (current === ui[old].defaultQuery) return ui[lang].defaultQuery
      return current
    })
    previousLang.current = lang
  }, [lang])

  // Going home remounts this component; stop any in-flight stream with it.
  useEffect(() => () => controllerRef.current?.abort(), [])

  function handleEvent(e: StreamEvent) {
    switch (e.event) {
      case 'tool_call':
        // Real tool names live in the trace list below; the headline stays a
        // generic phase line rather than a per-tool euphemism.
        setSteps((prev) => [...prev, { name: e.data.name, summary: null }])
        break
      case 'tool_result':
        // Pair FIFO by name onto the first unresolved step (DECISIONS: Frontend —
        // a turn emits all calls before any result, so LIFO pairing swaps payloads).
        setSteps((prev) => {
          const idx = prev.findIndex((s) => s.name === e.data.name && s.summary === null)
          if (idx === -1) return prev
          const next = prev.slice()
          next[idx] = { name: e.data.name, summary: e.data.summary }
          return next
        })
        break
      case 'status':
        if (e.data.phase === 'prose') setStatus(statusFor('prose', lang))
        break
      case 'answer':
        setAnswer(e.data)
        setStatus(null)
        setStreaming(false)
        break
      case 'error':
        setError(e.data.message)
        setStatus(null)
        setSteps([])
        setStreaming(false)
        break
    }
  }

  function run(raw: string) {
    const text = raw.trim()
    if (!text || streaming) return
    setQuery(text)
    setLastRun(text)
    setAnswer(null)
    setError(null)
    setStatus(t.thinking)
    setSteps([])
    setStreaming(true)

    const controller = new AbortController()
    controllerRef.current = controller
    streamAnswer(text, lang, handleEvent, controller.signal).catch((err) => {
      if (controller.signal.aborted) return // cancel is a stop, not an error
      setError(err instanceof Error ? err.message : String(err))
      setStatus(null)
      setStreaming(false)
    })
  }

  function cancel() {
    controllerRef.current?.abort()
    controllerRef.current = null
    setStatus(null)
    setSteps([])
    setStreaming(false)
  }

  return (
    <div className="flex h-full">
      <aside
        className={`hidden shrink-0 border-r border-[var(--border-soft)] transition-all md:block ${
          railOpen ? 'w-[288px]' : 'w-14'
        }`}
      >
        <div className={`flex items-center justify-between pt-4 ${railOpen ? 'px-4' : 'px-1.5'}`}>
          {railOpen && (
            <span className="pl-3 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--text-faint)]">
              {t.suggestions}
            </span>
          )}
          <button
            type="button"
            aria-label={railOpen ? 'Collapse sidebar' : 'Expand sidebar'}
            className="flex h-9 w-9 items-center justify-center rounded-[9px] text-[var(--text-faint)] transition hover:bg-[var(--fill-hover)] hover:text-[var(--text-primary)]"
            onClick={() => setRailOpen(!railOpen)}
          >
            <Icon name={railOpen ? 'panel' : 'menu'} size={15} />
          </button>
        </div>
        {railOpen && (
          <div className="h-[calc(100%-52px)] overflow-y-auto px-3 pb-6">
            {questions[lang].map((section) => (
              <section key={section.group} className="mt-5">
                <h2 className="mb-1 px-3 text-[10px] font-semibold uppercase tracking-[0.08em] text-[var(--text-faint)]">
                  {section.group}
                </h2>
                <div className="space-y-0.5">
                  {section.items.map((item) => (
                    <button
                      key={item}
                      type="button"
                      className={`min-h-10 w-full rounded-[10px] px-3 py-2 text-left text-[13px] leading-[1.35] transition ${
                        item === lastRun
                          ? 'bg-[var(--fill-hover)] font-medium text-[var(--text-primary)]'
                          : 'text-[var(--text-secondary)] hover:bg-[var(--fill-hover)]'
                      }`}
                      onClick={() => run(item)}
                    >
                      {item}
                    </button>
                  ))}
                </div>
              </section>
            ))}
          </div>
        )}
      </aside>

      <section className="min-w-0 flex-1 overflow-y-auto">
        <div
          className={`mx-auto flex min-h-full max-w-[800px] flex-col px-4 sm:px-8 ${
            empty ? 'justify-center py-10' : 'pt-8'
          }`}
        >
          {empty && (
            <div className="mx-auto max-w-[720px] text-center">
              <p className="text-[28px] font-semibold leading-[1.2] tracking-[-0.03em] text-[var(--text-primary)] [text-wrap:balance] sm:text-[34px]">
                <span className="text-[var(--accent-text)]">{t.hero.lead}</span>
                {t.hero.mid}
                <span className="text-[var(--text-quiet)]">{t.hero.tail}</span>
              </p>
            </div>
          )}

          {streaming && answer === null && error === null ? (
            <div className="flex min-h-[50vh] flex-col items-center justify-center gap-4 py-8 text-center">
              <div className="flex items-center gap-2.5">
                <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-[var(--accent)]" />
                <p className="text-[15px] font-medium tracking-[-0.01em] text-[var(--text-primary)]">
                  {status ?? t.thinking}
                </p>
              </div>
              {steps.length > 0 && <TraceList steps={steps} lang={lang} centered />}
            </div>
          ) : error !== null ? (
            <div className="mt-7 rounded-[14px] border border-red-500/30 bg-red-500/[0.06] px-5 py-4">
              <h2 className="text-[13px] font-semibold text-[var(--text-primary)]">
                {t.errorTitle}
              </h2>
              <p className="mt-1.5 text-[12px] leading-5 text-[var(--text-secondary)]">
                {t.errorHint}
              </p>
              {showRawError(error) && (
                <p className="mt-2 font-mono text-[10px] text-[var(--text-tertiary)]">{error}</p>
              )}
            </div>
          ) : answer !== null ? (
            <>
              {steps.length > 0 && !answer.refused && (
                <details
                  open
                  className="group mt-4 rounded-[14px] border border-[var(--border)] bg-[var(--surface)] shadow-card"
                >
                  <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between px-4 text-[12px] font-semibold [&::-webkit-details-marker]:hidden">
                    <span className="inline-flex items-center gap-2">
                      <span className="text-[var(--accent-text)]">
                        <Icon name="sparkle" size={13} />
                      </span>
                      {t.traceTitle}
                    </span>
                    <span className="inline-flex items-center gap-2 font-mono text-[11px] font-normal text-[var(--text-faint)]">
                      {t.stepCount(steps.length)}
                      <span className="transition-transform group-open:rotate-180">
                        <Icon name="chevron-down" size={13} />
                      </span>
                    </span>
                  </summary>
                  <div className="px-4 pb-4 pt-0.5">
                    <TraceList steps={steps} lang={lang} card />
                  </div>
                </details>
              )}
              <ContractAnswer answer={answer} lang={lang} />
            </>
          ) : null}

          {/* Same element in every phase so the input keeps focus and value
              across phase changes; only the wrapper moves. */}
          <div
            className={
              empty
                ? 'mx-auto mt-8 w-full max-w-[720px]'
                : 'sticky bottom-0 z-10 -mx-4 mt-auto border-t border-[var(--border-soft)] bg-[var(--app-bg)] px-4 pb-4 pt-3 sm:-mx-8 sm:px-8'
            }
          >
            <div className="flex h-13 items-center gap-3 rounded-[16px] border border-[var(--border)] bg-[var(--surface)] pl-4 pr-2 shadow-card focus-within:border-[var(--accent)]">
              <span className="shrink-0 text-[var(--text-faint)]">
                <Icon name="search" size={16} />
              </span>
              <input
                aria-label={t.ask}
                className="h-10 min-w-0 flex-1 bg-transparent text-[14px] text-[var(--text-primary)] outline-none placeholder:text-[var(--text-faint)]"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    run(query)
                  }
                }}
                placeholder={t.ask}
              />
              {streaming ? (
                <button
                  type="button"
                  className="flex h-10 shrink-0 items-center gap-2 rounded-[12px] border border-[var(--border)] px-3.5 text-[11px] font-semibold text-[var(--text-secondary)] transition hover:text-[var(--text-primary)]"
                  onClick={cancel}
                >
                  {t.cancel}
                  <Icon name="close" size={12} />
                </button>
              ) : (
                <button
                  type="button"
                  aria-label={t.run}
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[12px] bg-[var(--accent)] text-[var(--accent-contrast)] transition hover:opacity-90 disabled:opacity-60"
                  disabled={!query.trim()}
                  onClick={() => run(query)}
                >
                  <Icon name="arrow" size={16} />
                </button>
              )}
            </div>
          </div>

          {empty && (
            <div className="mx-auto max-w-[720px] text-center">
              {stats && (
                <p className="mt-10 text-[12px] text-[var(--text-tertiary)]">
                  {t.windowLine(fmtCount(stats.total, lang))}
                </p>
              )}
              <div
                className={`flex flex-wrap items-center justify-center gap-x-5 gap-y-2 text-[11px] text-[var(--text-faint)] ${
                  stats ? 'mt-3' : 'mt-12'
                }`}
              >
                <span className="font-semibold uppercase tracking-[0.08em]">
                  {t.sourcesEyebrow}
                </span>
                {sourceNames[lang].map((name, i) => {
                  const n = stats?.sources[sourceCodes[i]]
                  return (
                    <span key={name} className="inline-flex items-center gap-2">
                      {name}
                      {n === undefined ? (
                        <span
                          aria-hidden="true"
                          className="badge-pulse inline-block h-4 w-8 rounded-full bg-[var(--fill-soft)]"
                        />
                      ) : (
                        <span className="badge-pulse rounded-full bg-[var(--fill-soft)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-secondary)]">
                          {fmtCount(n, lang)}
                        </span>
                      )}
                    </span>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
