import logging
import re
from typing import Literal

from techanizer.agent.schema import Fact, TableSource

Lang = Literal["en", "ru"]

logger = logging.getLogger(__name__)

# Title + headers per table source, both locales. Stage 1 emits only a TableSpec
# (kind + source + rows); assemble() attaches these labels so the same payload
# renders localized without the model ever writing a label. Bars tables have no
# header row, so their headers list is empty.
TABLE_LABELS: dict[TableSource, dict[Lang, tuple[str, list[str]]]] = {
    "skill_frequency": {
        "en": ("Most-common skills", []),
        "ru": ("Самые частые навыки", []),
    },
    "salary_by_currency": {
        "en": ("Salaries by currency", ["Currency", "Roles", "Median max/mo"]),
        "ru": ("Зарплаты по валютам", ["Валюта", "Ролей", "Медиана/мес"]),
    },
    "salary_by_seniority": {
        "en": ("Salary by seniority", ["Seniority", "Roles", "Median max/mo"]),
        "ru": ("Зарплаты по уровню", ["Уровень", "Ролей", "Медиана/мес"]),
    },
    "top_salaries": {
        "en": ("Highest-paid roles", ["Company", "Title", "Salary"]),
        "ru": ("Самые высокооплачиваемые роли", ["Компания", "Должность", "Зарплата"]),
    },
    "vector_search": {
        "en": ("Closest matches", ["Company", "Title", "Seniority", "Similarity"]),
        "ru": ("Ближайшие совпадения", ["Компания", "Должность", "Уровень", "Сходство"]),
    },
}

# The code-owned refusal message, one per locale. When stage 1 sets refused=true,
# assemble() returns this as key_finding and nothing else — the same "code owns
# labels, model writes only data" split as TABLE_LABELS.
REFUSAL: dict[Lang, str] = {
    "en": (
        "I can't answer that from this corpus. I cover skills, salaries and roles "
        'from HN "Who is Hiring", Remotive, Web3.career and Habr Career over a '
        "rolling 90-day window."
    ),
    "ru": (
        "Не могу ответить на это по имеющимся данным. Я отвечаю про навыки, "
        'зарплаты и роли с четырёх досок вакансий — HN "Who is Hiring", Remotive, '
        "Web3.career и Habr Career — за последние 90 дней."
    ),
}


def format_int(value: int | float, lang: Lang) -> str:
    # EN groups thousands with commas (1,604); RU uses spaces (1 604).
    grouped = f"{int(value):,}"
    return grouped.replace(",", " ") if lang == "ru" else grouped


def format_percent(value: int | float, lang: Lang) -> str:
    # EN decimal point, RU decimal comma (24.5% vs 24,5%).
    text = f"{value}%"
    return text.replace(".", ",") if lang == "ru" else text


def format_value(value: int | float | str, kind: str, lang: Lang) -> str:
    # A text fact (the named entity) fills verbatim; numbers are locale-formatted.
    if isinstance(value, str) or kind == "text":
        return str(value)
    return format_percent(value, lang) if kind == "percent" else format_int(value, lang)


_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
# Whitespace a dropped placeholder leaves behind: "{a} {b}" -> " {b}".
_STRAY_SPACE = re.compile(r"\s{2,}")


def fill_placeholders(prose: str, facts: list[Fact], lang: Lang) -> str:
    # Replace every {key} with its locale-formatted value. An unknown key means
    # the stage-2 model invented a placeholder not in the payload: it drops out
    # of the sentence (warned, never fatal) so one invented key cannot fail the
    # whole answer — the numbers it never carried still ship.
    by_key = {f.key: f for f in facts}

    def sub(match: re.Match[str]) -> str:
        fact = by_key.get(match.group(1))
        if fact is None:
            logger.warning("dropping invented placeholder {%s}", match.group(1))
            return ""
        return format_value(fact.value, fact.kind, lang)

    filled = _PLACEHOLDER.sub(sub, prose)
    return _STRAY_SPACE.sub(" ", filled).strip()
