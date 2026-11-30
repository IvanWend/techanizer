import { useEffect, useState } from 'react'
import { Analysis } from './components/Analysis'
import { LanguageToggle, ThemeToggle } from './components/chrome'
import { Icon } from './components/Icon'
import { ui, type Lang } from './lib/i18n'

type Theme = 'dark' | 'light'

function App() {
  // Bumping the key remounts Analysis: the logo tile is the "home" button and
  // returns the app to a fresh empty state.
  const [homeKey, setHomeKey] = useState(0)
  const [lang, setLang] = useState<Lang>(() => {
    const saved = localStorage.getItem('techanizer-lang')
    return saved === 'ru' ? 'ru' : 'en'
  })
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = localStorage.getItem('techanizer-theme')
    if (saved === 'dark' || saved === 'light') return saved
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  })
  const t = ui[lang]

  useEffect(() => {
    localStorage.setItem('techanizer-theme', theme)
    document.documentElement.dataset.theme = theme
  }, [theme])

  useEffect(() => {
    localStorage.setItem('techanizer-lang', lang)
  }, [lang])

  return (
    <main
      className={`theme-${theme} flex h-dvh flex-col overflow-hidden bg-[var(--app-bg)] text-[var(--text-primary)]`}
    >
      <header className="flex h-16 shrink-0 items-center justify-between border-b border-[var(--border-soft)] bg-[var(--surface)] px-4 sm:px-7">
        <div className="flex h-full items-center gap-3">
          <button
            type="button"
            aria-label="Techanizer home"
            onClick={() => setHomeKey((k) => k + 1)}
            className="flex h-7 w-7 items-center justify-center rounded-[8px] bg-[var(--accent)] text-[var(--accent-contrast)] transition hover:opacity-90"
          >
            <Icon name="bolt" size={15} />
          </button>
          <span className="text-[15px] font-semibold tracking-[-0.01em]">Techanizer</span>
          <span className="hidden h-4 w-px bg-[var(--border)] lg:block" />
          <span className="hidden items-center gap-2 rounded-full border border-[var(--border)] bg-[var(--app-bg)] px-3 py-1 text-[11px] font-medium text-[var(--text-tertiary)] lg:inline-flex">
            <span className="text-[var(--accent-text)]">
              <Icon name="sparkle" size={13} />
            </span>
            {t.pill}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <LanguageToggle lang={lang} onChange={setLang} />
          <ThemeToggle theme={theme} onToggle={() => setTheme(theme === 'dark' ? 'light' : 'dark')} />
        </div>
      </header>
      <div className="min-h-0 flex-1">
        <Analysis key={homeKey} lang={lang} />
      </div>
    </main>
  )
}

export default App
