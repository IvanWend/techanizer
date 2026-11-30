import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { ReactNode } from 'react'
import { Icon } from './Icon'
import { ui, type Lang } from '../lib/i18n'
import { makeCitationPlugin, makeHighlightPlugin } from '../lib/highlight'
import type { Answer, Cell, Quote, Table } from '../lib/types'

// Display caps are UI law: the model is prompted to cap too, but the render is
// the last line of defence against a 20-row table or a chip wall.
const MAX_BARS = 10
const MAX_QUOTES = 5
const MAX_CHIPS = 8

const CURRENCY_SYMBOL: Record<string, string> = {
  USD: '$',
  EUR: '€',
  RUB: '₽',
  GBP: '£',
  CAD: 'C$',
  AUD: 'A$',
}

function fmtInt(n: number | null | undefined, lang: Lang): string | null {
  if (n === null || n === undefined) return null
  return new Intl.NumberFormat(lang === 'ru' ? 'ru-RU' : 'en-US').format(n)
}

function currencySymbol(code: string | null | undefined): string {
  if (!code) return ''
  return CURRENCY_SYMBOL[code] ?? `${code} `
}

type SalaryFields = {
  salary_min?: number | null
  salary_max?: number | null
  salary_currency?: string | null
}

// The boards store absent enums as the string "unknown", not null, so truthiness
// alone would render an "UNKNOWN" badge.
function isBlank(value: string | null | undefined): boolean {
  return !value || value.trim() === '' || value.toLowerCase() === 'unknown'
}

function salaryLine(fields: SalaryFields, lang: Lang, monthly: string): string | null {
  const sym = currencySymbol(fields.salary_currency)
  const lo = fmtInt(fields.salary_min, lang)
  const hi = fmtInt(fields.salary_max, lang)
  if (lo !== null && hi !== null && lo !== hi) return `${sym}${lo}–${hi} ${monthly}`
  if (hi !== null) return `${sym}${hi} ${monthly}`
  if (lo !== null) return `${sym}${lo}+ ${monthly}`
  return null
}

// The inline-highlight vocabulary: quotes' stacks plus the first column of every
// bars table (the skill names). This is what the prose may mention, expanded
// through the surface-form dictionary in lib/highlight.ts.
function collectSkills(answer: Answer): string[] {
  const skills = new Set<string>()
  for (const q of answer.quotes) {
    if (Array.isArray(q.stack)) {
      for (const s of q.stack) if (typeof s === 'string') skills.add(s)
    }
  }
  for (const t of answer.tables) {
    if (t.kind !== 'bars') continue
    for (const row of t.rows) {
      const first = row[0]
      if (typeof first === 'string') skills.add(first)
    }
  }
  return Array.from(skills)
}

function fmtCell(cell: Cell, lang: Lang): string {
  if (cell === null || cell === undefined) return '—'
  if (typeof cell === 'number') return fmtInt(cell, lang) ?? '—'
  return cell
}

function Bars({ rows, lang }: { rows: Cell[][]; lang: Lang }) {
  const data = rows.slice(0, MAX_BARS).map((row, index) => ({
    key: `${String(row[0] ?? '')}-${index}`,
    label: typeof row[0] === 'string' ? row[0] : String(row[0] ?? '—'),
    value: Number(row[1] ?? 0),
  }))
  const max = Math.max(1, ...data.map((d) => d.value))
  return (
    <div className="px-5 pb-3 pt-1">
      {data.map((row, index) => (
        <div
          key={row.key}
          className="grid min-h-10 grid-cols-[24px_104px_1fr_40px] items-center gap-3"
        >
          <span className="font-mono text-[11px] text-[var(--text-faint)]">
            {String(index + 1).padStart(2, '0')}
          </span>
          <span className="truncate text-[13.5px] font-medium text-[var(--text-secondary)]">
            {row.label}
          </span>
          <div className="h-2 overflow-hidden rounded-full bg-[var(--fill-soft)]">
            <div
              className="h-full rounded-full bg-[var(--accent)]"
              style={{
                width: `${Math.round((row.value / max) * 100)}%`,
                opacity: index === 0 ? 1 : 0.5,
              }}
            />
          </div>
          <span className="text-right font-mono text-[12px] text-[var(--text-secondary)]">
            {fmtInt(row.value, lang)}
          </span>
        </div>
      ))}
    </div>
  )
}

function DataTable({ headers, rows, lang }: { headers: string[]; rows: Cell[][]; lang: Lang }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left">
        {headers.length > 0 && (
          <thead>
            <tr className="border-b border-[var(--border)]">
              {headers.map((header, index) => (
                <th
                  key={`${header}-${index}`}
                  className={`px-3 py-1.5 font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-[var(--text-faint)] ${
                    index ? 'text-right' : ''
                  }`}
                >
                  {header}
                </th>
              ))}
            </tr>
          </thead>
        )}
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex} className="border-b border-[var(--border-soft)] last:border-0">
              {row.map((cell, cellIndex) => (
                <td
                  key={cellIndex}
                  className={`whitespace-nowrap px-3 py-2 font-mono text-[11px] ${
                    cellIndex ? 'text-right text-[var(--text-secondary)]' : 'text-[var(--text-primary)]'
                  }`}
                >
                  {fmtCell(cell, lang)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function TablePanel({ table, lang }: { table: Table; lang: Lang }) {
  return (
    <section className="overflow-hidden rounded-[18px] border border-[var(--border)] bg-[var(--surface)] shadow-card">
      <div className="border-b border-[var(--fill-soft)] px-5 py-3.5">
        <p className="text-[14px] font-semibold text-[var(--text-primary)]">{table.title}</p>
      </div>
      {table.kind === 'bars' ? (
        <Bars rows={table.rows} lang={lang} />
      ) : (
        <div className="p-3">
          <DataTable headers={table.headers} rows={table.rows} lang={lang} />
        </div>
      )}
    </section>
  )
}

function QuoteCard({ quote, lang }: { quote: Quote; lang: Lang }) {
  const t = ui[lang]
  const salary = salaryLine(quote, lang, t.perMonth)
  const seniority = isBlank(quote.seniority) ? null : quote.seniority
  const stack = (quote.stack ?? []).filter((s) => typeof s === 'string')
  const shown = stack.slice(0, MAX_CHIPS)
  const hidden = stack.length - shown.length
  const [open, close] = lang === 'ru' ? ['«', '»'] : ['“', '”']
  return (
    <article
      id={`quote-${quote.id}`}
      className="rounded-[16px] border border-[var(--border)] bg-[var(--surface)] shadow-card"
    >
      <div className="flex items-start justify-between gap-2 p-4 pb-2.5">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="shrink-0 rounded-full bg-[var(--status-bg)] px-2 py-0.5 font-mono text-[10px] text-[var(--accent-text)]">
              [{quote.id}]
            </span>
            <p className="truncate text-[12px] font-semibold text-[var(--text-primary)]">
              {quote.company ?? '—'}
            </p>
          </div>
          <p className="mt-0.5 truncate text-[11px] text-[var(--text-tertiary)]">
            {quote.title ?? ''}
          </p>
        </div>
        {quote.url ? (
          <a
            href={quote.url}
            target="_blank"
            rel="noopener noreferrer"
            className="flex shrink-0 items-center gap-1 rounded-full border border-[var(--border)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-tertiary)] transition hover:border-[var(--accent)] hover:text-[var(--accent-text)]"
          >
            {quote.source}
            <Icon name="external" size={10} />
          </a>
        ) : (
          quote.source && (
            <span className="shrink-0 rounded-full border border-[var(--border)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-tertiary)]">
              {quote.source}
            </span>
          )
        )}
      </div>
      <div className="space-y-2 border-t border-[var(--border-soft)] p-4 pt-2.5">
        {seniority && (
          <span className="inline-block rounded-full border border-[var(--border)] px-2 py-0.5 font-mono text-[9px] tracking-[0.04em] text-[var(--text-tertiary)]">
            {seniority.toUpperCase()}
          </span>
        )}
        <p className="font-mono text-[12px] font-medium text-[var(--text-primary)]">
          {salary ?? t.salaryNotStated}
        </p>
        {stack.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {shown.map((skill) => (
              <span
                key={skill}
                className="rounded-full bg-[var(--fill-soft)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-secondary)]"
              >
                {skill}
              </span>
            ))}
            {hidden > 0 && (
              <span className="rounded-full px-2 py-0.5 font-mono text-[10px] text-[var(--text-faint)]">
                {t.more(hidden)}
              </span>
            )}
          </div>
        )}
        {quote.description && (
          <p className="line-clamp-3 text-[12px] leading-5 text-[var(--text-tertiary)]">
            {quote.description}
          </p>
        )}
        <blockquote className="text-[13.5px] leading-[1.6] text-[var(--text-secondary)]">
          {open}
          {quote.text}
          {close}
        </blockquote>
      </div>
    </article>
  )
}

function scrollToQuote(id: number) {
  document.getElementById(`quote-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

// The citation plugin emits <a href="#quote-N"> for each [n] in the sentence;
// mapped here so the marker scrolls to its evidence card (the anchor renders
// as a small button, styled like the old chip). A real link passes through
// unchanged.
function CitationAnchor({ href, children }: { href?: string; children?: ReactNode }) {
  const match = /^#quote-(\d+)$/.exec(href ?? '')
  if (match) {
    return (
      <button
        type="button"
        onClick={() => scrollToQuote(Number(match[1]))}
        className="mx-0.5 rounded-full bg-[var(--status-bg)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--accent-text)] transition hover:opacity-75"
      >
        {children}
      </button>
    )
  }
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  )
}

export { Bars, DataTable, TablePanel }

export function ContractAnswer({ answer, lang }: { answer: Answer; lang: Lang }) {
  const t = ui[lang]
  if (answer.refused) {
    // A refusal is a muted scope message, not an answer: no tables or quotes.
    // key_finding carries the code-owned localized refusal text.
    return (
      <div className="mt-6 rounded-[14px] border border-[var(--border)] bg-[var(--surface)] px-5 py-6 shadow-card">
        <h1 className="text-[14px] font-medium leading-[1.4] text-[var(--text-secondary)]">
          {answer.key_finding}
        </h1>
      </div>
    )
  }
  const plugin = makeHighlightPlugin(collectSkills(answer))
  const quotes = answer.quotes.slice(0, MAX_QUOTES)
  return (
    <div className="mt-6 space-y-8">
      {/* One sentence, one duty (output-contract v2): the headline/key_finding
          pair collapsed — this is now the whole answer prose. The [n] markers
          inside it are the only citation chips (rendered as jump buttons by
          CitationAnchor); the evidence cards below carry the matching [n] as
          their scroll target. */}
      <h1 className="text-[16px] font-semibold leading-[1.45] text-[var(--text-primary)]">
        <Markdown
          remarkPlugins={[remarkGfm]}
          rehypePlugins={[plugin, makeCitationPlugin()]}
          components={{ a: CitationAnchor }}
        >
          {answer.key_finding}
        </Markdown>
      </h1>

      {answer.tables.map((table, index) => (
        <TablePanel key={index} table={table} lang={lang} />
      ))}

      {quotes.length > 0 && (
        <section>
          <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <p className="text-[14px] font-semibold text-[var(--text-primary)]">{t.quotesTitle}</p>
            <p className="text-[11px] text-[var(--text-faint)]">{t.quotesSubtitle}</p>
          </div>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-4">
            {quotes.map((q) => (
              <QuoteCard key={q.id} quote={q} lang={lang} />
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
