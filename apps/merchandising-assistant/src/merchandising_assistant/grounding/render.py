"""Insert figures and names into the model's text; reject anything the model typed itself.

Every number comes from an explicit reference to a result value, a query filter or an
entity name. Typed digits, spelled quantities, unknown references, markup and links reject
the whole text, for every outcome (SC-13, SC-14).

Implements: T-109, T-126, FR-ASK-01, FR-ASK-02, ADR-02, SC-13, SC-14
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from merchandising_assistant.domain.errors import UnsupportedFigureError
from merchandising_assistant.domain.models import MetricResult, Outcome

_REFERENCE = re.compile(
    r"\{(r\d+)\.(value|date_from|date_to|store_id|product_id|supplier_id)\}|\{(e\d+)\.(name|id)\}"
    r"|\{(c\d+)\.(first_date|last_date)\}"
)
_QUANTITY_WORDS = re.compile(
    r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|"
    r"thousands?|millions?|billions?|dozens?|couple|half|halved|twice|thrice|double|doubled|triple|tripled|"
    r"quadruple|quadrupled|thirds|fifths|quartered)\b"
    # "a third", "a quarter of": fractions, unlike "the last quarter" or "third-party".
    r"|\b(a|an|one|two|three|another)[\s-]+(third|quarter|fourth|fifth|tenth)s?\b(?!-)"
    r"|\b(third|quarter|fifth|tenth)\s+of\s+(the\s+)?(sales|stock|units|total|amount|value|previous|prior)\b",
    re.IGNORECASE,
)
# Letters against a figure, or a magnitude after it, would change what it says: "{r1.value}k".
_RESCALED = re.compile(
    r"[^\W\d_]\{r\d+\.value\}|\{r\d+\.value\}(?:[^\W\d_]|[ \u00a0-]?(?:k|m|mm|mn|mil|bn|b|x|grand|lakhs?|crores?)\b)",
    re.IGNORECASE,
)
_MARKUP = re.compile(r"[<>`]|\]\(|\*\*|https?:|www\.", re.IGNORECASE)


@dataclass(frozen=True)
class Figure:
    label: str
    value: str
    unit: str


@dataclass(frozen=True)
class Rendered:
    text: str
    figures: tuple[Figure, ...]


def plain_value(result: MetricResult) -> str:
    """The exact decimal string of the API: two places for money, as stored otherwise."""
    value = result.value.quantize(Decimal("0.01")) if result.unit == "USD" else result.value
    return f"{value:f}"


def format_value(result: MetricResult) -> str:
    if result.unit == "USD":
        amount = result.value.quantize(Decimal("0.01"))
        return f"{'-' if amount < 0 else ''}USD {abs(amount):,}"
    return f"{result.value:,} {result.unit}"


def render_answer(
    text: str,
    outcome: Outcome,
    results: Mapping[str, MetricResult],
    entities: Mapping[str, tuple[str, str]],
    covered: Mapping[str, tuple[str, str]] | None = None,
) -> Rendered:
    """``entities`` maps a reference to (ID, name), from ``find_entity`` results only; ``covered``
    to the (first, last) published date, from a refusal for a period outside them."""
    if _RESCALED.search(text):
        raise UnsupportedFigureError("the text rescales a figure")
    plain = _REFERENCE.sub(" ", text)
    if any(unicodedata.category(ch).startswith("N") for ch in plain) or _QUANTITY_WORDS.search(plain):
        raise UnsupportedFigureError("the text contains a figure that is not a reference")
    if "{" in plain or "}" in plain:
        raise UnsupportedFigureError("the text contains an unknown reference")
    if _MARKUP.search(plain):
        raise UnsupportedFigureError("the text contains markup or a link")

    figures: dict[str, Figure] = {}

    def insert(match: re.Match[str]) -> str:
        if match[5]:
            period = (covered or {}).get(match[5])
            if period is None:
                raise UnsupportedFigureError("the text refers to a coverage that was not reported")
            return period[0] if match[6] == "first_date" else period[1]
        if match[3]:
            entity = entities.get(match[3])
            if entity is None:
                raise UnsupportedFigureError("the text refers to an entity that was not found")
            return entity[1] if match[4] == "name" else entity[0]
        result = results.get(match[1])
        if result is None:
            raise UnsupportedFigureError("the text refers to a result that does not exist")
        if match[2] == "value":
            figures[match[1]] = Figure(result.label, plain_value(result), result.unit)
            return format_value(result)
        if match[2] not in result.params:
            raise UnsupportedFigureError("the text refers to a filter that was not used")
        return result.params[match[2]]

    rendered = _REFERENCE.sub(insert, text)
    if outcome is Outcome.ANSWERED and not figures:
        raise UnsupportedFigureError("an answer must refer to at least one result value")
    if outcome is not Outcome.ANSWERED and figures:
        raise UnsupportedFigureError("only an answer may show a result value")
    clean = "".join(ch for ch in rendered if ch == "\n" or unicodedata.category(ch)[0] != "C").strip()
    return Rendered(clean, tuple(figures.values()))


def render(text: str, outcome: Outcome, results: Mapping[str, MetricResult]) -> str:
    return render_answer(text, outcome, results, {}).text
