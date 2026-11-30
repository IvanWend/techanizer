import { Icon } from './Icon'
import type { Lang } from '../lib/i18n'

export function LanguageToggle({
  lang,
  onChange,
}: {
  lang: Lang
  onChange: (lang: Lang) => void
}) {
  return (
    <div
      className="flex overflow-hidden rounded-[12px] border border-[var(--border)] bg-[var(--surface)]"
      role="group"
      aria-label="Language"
    >
      {(['en', 'ru'] as const).map((option) => (
        <button
          key={option}
          type="button"
          aria-pressed={lang === option}
          onClick={() => onChange(option)}
          className={`h-10 min-w-11 px-2.5 text-[11px] tracking-[0.04em] transition ${
            lang === option
              ? 'bg-[var(--accent)] font-bold text-[var(--accent-contrast)]'
              : 'font-semibold text-[var(--text-faint)] hover:text-[var(--text-primary)]'
          }`}
        >
          {option.toUpperCase()}
        </button>
      ))}
    </div>
  )
}

export function ThemeToggle({
  theme,
  onToggle,
}: {
  theme: 'dark' | 'light'
  onToggle: () => void
}) {
  const next = theme === 'dark' ? 'light' : 'dark'
  return (
    <button
      type="button"
      aria-label={`Switch to ${next} theme`}
      onClick={onToggle}
      className="flex h-10 w-10 items-center justify-center rounded-[12px] border border-[var(--border)] bg-[var(--surface)] text-[var(--text-tertiary)] transition hover:text-[var(--accent-text)]"
    >
      <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={16} />
    </button>
  )
}
