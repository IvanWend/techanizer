import pytest
from pydantic import ValidationError

from techanizer.agent.locale import (
    TABLE_LABELS,
    fill_placeholders,
    format_int,
    format_percent,
)
from techanizer.agent.schema import Fact, Prose, TableSource

# Every code-labeled TableSource must be localizable, or assemble() KeyErrors
# on a model that names a source the labels table forgot. "sql" is the one
# exception: free-query tables carry model-written English labels by design
# (see schema.TableSource), so it is deliberately not in TABLE_LABELS.
_ALL_SOURCES: set[TableSource] = {
    "skill_frequency",
    "salary_by_currency",
    "salary_by_seniority",
    "top_salaries",
    "vector_search",
}


def test_format_int_grouping() -> None:
    assert format_int(1604, "en") == "1,604"
    assert format_int(1604, "ru") == "1 604"


def test_format_percent_decimal() -> None:
    assert format_percent(24.5, "en") == "24.5%"
    assert format_percent(24.5, "ru") == "24,5%"


def test_fill_placeholders_resolves_facts() -> None:
    facts = [Fact(key="n_roles", value=1604), Fact(key="share", value=24.5, kind="percent")]
    assert fill_placeholders("{n_roles} roles", facts, "en") == "1,604 roles"
    assert fill_placeholders("{share} growth", facts, "ru") == "24,5% growth"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("python", "python"),  # name fact from d1's payload (top skill)
        ("Adyen", "Adyen"),
    ],
)
def test_fill_placeholders_text_fact_verbatim(value: str, expected: str) -> None:
    # A text fact is the entity name the prose must crown; it fills verbatim,
    # never locale- or number-formatted, in both locales.
    facts = [Fact(key="top_skill", value=value, kind="text")]
    for lang in ("en", "ru"):
        assert fill_placeholders("Top skill: {top_skill}", facts, lang) == f"Top skill: {expected}"


def test_fill_placeholders_drops_unknown_key() -> None:
    # An invented key must not fail the whole answer: it drops out, the stray
    # whitespace it leaves behind collapses, and the real facts still ship.
    assert (
        fill_placeholders(
            "after {missing} comes {n_roles}", [Fact(key="n_roles", value=1604)], "en"
        )
        == "after comes 1,604"
    )


def test_prose_rejects_bare_digits() -> None:
    # A literal figure is a violation; pydantic-ai rejects (and retries) on it.
    with pytest.raises(ValidationError):
        Prose(key_finding="Python appears in 1604 roles [1]")
    # Citations [1] and {placeholders} are the only digits allowed.
    Prose(key_finding="Python leads with {n} roles [1]")


def test_table_labels_cover_every_source() -> None:
    assert set(TABLE_LABELS) == _ALL_SOURCES
    for labels in TABLE_LABELS.values():
        assert set(labels) == {"en", "ru"}
        for title, headers in labels.values():
            assert isinstance(title, str) and title
            assert isinstance(headers, list)
