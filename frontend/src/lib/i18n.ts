// UI chrome and the suggested queries, both locales. Agent prose and table
// labels come from the backend. Every suggestion is a free-text query that fills
// the input and maps to one sql_query / vector_search — a question the tools
// cannot answer (geography, trends, role-scoped skills) makes the agent loop
// until it hits the tool-call cap.

export type Lang = 'en' | 'ru'

type Messages = {
  pill: string
  ask: string
  defaultQuery: string
  run: string
  cancel: string
  complete: string
  thinking: string
  // Hero statement, three spans: accent lead, plain middle, quiet tail.
  hero: { lead: string; mid: string; tail: string }
  sourcesEyebrow: string
  windowLine: (n: string) => string
  suggestions: string
  errorTitle: string
  errorHint: string
  // Contract render chrome.
  quotesTitle: string
  quotesSubtitle: string
  salaryNotStated: string
  perMonth: string
  more: (n: number) => string
  // Agent trace.
  traceTitle: string
  stepCount: (n: number) => string
  results: (n: number) => string
  noMatch: string
}

function ruPostings(n: string): string {
  const digits = Number(n.replace(/\D/g, ''))
  const m10 = digits % 10
  const m100 = digits % 100
  if (m10 === 1 && m100 !== 11) return `${n} вакансия за последние 90 дней`
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return `${n} вакансии за последние 90 дней`
  return `${n} вакансий за последние 90 дней`
}

function ruSteps(n: number): string {
  const m10 = n % 10
  const m100 = n % 100
  if (m10 === 1 && m100 !== 11) return `${n} шаг`
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return `${n} шага`
  return `${n} шагов`
}

const en: Messages = {
  pill: 'AI tech-market analyst',
  ask: 'Ask the corpus…',
  defaultQuery: 'Which skills appear in the most roles?',
  run: 'Run query',
  cancel: 'Stop',
  complete: 'Analysis ready',
  thinking: 'Thinking…',
  hero: {
    lead: 'AI agent',
    mid: ' analyzes IT vacancies ',
    tail: 'and answers with quotes from the original.',
  },
  sourcesEyebrow: 'Sources',
  windowLine: (n) => `${n} postings over the last 90 days`,
  suggestions: 'Suggested',
  errorTitle: 'Something went wrong',
  errorHint: 'The query could not be completed. Try again.',
  quotesTitle: 'Quotes from postings',
  quotesSubtitle: 'verbatim, linked to the original',
  salaryNotStated: 'Salary not stated',
  perMonth: '/mo',
  more: (n) => `+${n} more`,
  traceTitle: 'Agent analysis trace',
  stepCount: (n) => `${n} step${n === 1 ? '' : 's'}`,
  results: (n) => `${n} results`,
  noMatch: 'no match',
}

const ru: Messages = {
  pill: 'AI-аналитик тех-рынка',
  ask: 'Задать вопрос по базе…',
  defaultQuery: 'Какие навыки упоминаются в наибольшем числе ролей?',
  run: 'Запустить',
  cancel: 'Стоп',
  complete: 'Анализ готов',
  thinking: 'Анализируем…',
  hero: {
    lead: 'AI-агент',
    mid: ' анализирует IT-вакансии ',
    tail: 'и отвечает с цитатами из оригинала.',
  },
  sourcesEyebrow: 'Источники',
  windowLine: ruPostings,
  suggestions: 'Предложенные',
  errorTitle: 'Что-то пошло не так',
  errorHint: 'Не удалось выполнить запрос. Попробуйте ещё раз.',
  quotesTitle: 'Цитаты из вакансий',
  quotesSubtitle: 'дословно, со ссылкой на оригинал',
  salaryNotStated: 'Зарплата не указана',
  perMonth: '/мес',
  more: (n) => `+${n} ещё`,
  traceTitle: 'Ход анализа агента',
  stepCount: ruSteps,
  results: (n) => `${n} результатов`,
  noMatch: 'совпадений нет',
}

export const ui: Record<Lang, Messages> = { en, ru }

// DB source codes, aligned index-for-index with sourceNames below.
export const sourceCodes = ['hn', 'remotive', 'web3', 'habr'] as const

// Display names for the four corpus sources.
export const sourceNames: Record<Lang, string[]> = {
  en: ['HN "Who is Hiring"', 'Remotive', 'Web3.career', 'Habr Career'],
  ru: ['HN «Who is Hiring»', 'Remotive', 'Web3.career', 'Habr Career'],
}

export const questions: Record<Lang, { group: string; items: string[] }[]> = {
  en: [
    {
      group: 'SKILLS',
      items: [
        'What are the top 5 skills in the corpus?',
        'How many postings mention Python, and how many SQL?',
        'Which appears more often — Docker or Kubernetes?',
      ],
    },
    {
      group: 'SALARIES',
      items: [
        'What is the median salary by level, in USD?',
        'What are the 10 highest-paid roles in USD?',
        'Which currency has the most stated salaries?',
      ],
    },
    {
      group: 'ROLES',
      items: [
        'Which posting has the highest salary in USD?',
        'Find a remote MLOps engineer role and name the company',
        'Find a remote DevOps engineer role and name the company',
      ],
    },
  ],
  ru: [
    {
      group: 'НАВЫКИ',
      items: [
        'Какие 5 навыков встречаются чаще всего?',
        'Сколько вакансий упоминают Python, а сколько SQL?',
        'Что упоминается чаще — Docker или Kubernetes?',
      ],
    },
    {
      group: 'ЗАРПЛАТЫ',
      items: [
        'Какая медианная зарплата по уровням в RUB?',
        'Топ-10 самых высокооплачиваемых ролей в RUB',
        'В какой валюте указано больше всего зарплат?',
      ],
    },
    {
      group: 'РОЛИ',
      items: [
        'У какой вакансии самая высокая зарплата в RUB?',
        'Найди удалённую вакансию MLOps-инженера и назови компанию',
        'Найди удалённую вакансию DevOps-инженера и назови компанию',
      ],
    },
  ],
}
