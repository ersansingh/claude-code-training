"""Look for one person in one raw object, and blank what may be blanked.

The deletion reads every object itself instead of trusting an index, so it does not matter
whether the worker ever read the object, rejected it or knew its supplier. Every value is
looked at. Personal-data columns are blanked as before, and so is a match in a column that no
contract loads. A match anywhere else, and anything that cannot be parsed, is left for a
person, with the reason.

Only the keyed hash of the identifier is known, so a value is compared whole, or by the email
addresses and phone numbers found inside it. A value that only resembles the identifier (the
same digits under other letters, or the identifier inside a longer code) may be somebody
else's: it is never blanked, and the object is named for a person.

Implements: T-136, NFR-09, SC-20, SC-37
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from merchandising_assistant.domain.errors import DomainError
from merchandising_assistant.ingestion.cdc_reader import read_change_file, write_change_file
from merchandising_assistant.privacy.detectors import identifiers_in
from merchandising_assistant.privacy.subject_index import digits_of, normalise, subject_hash

# Byte-for-byte different encodings of the same rows, tried until one is not already taken.
_CSV_STYLES: tuple[tuple[str, Literal[0, 1]], ...] = (
    ("\n", csv.QUOTE_MINIMAL),
    ("\r\n", csv.QUOTE_MINIMAL),
    ("\n", csv.QUOTE_ALL),
    ("\r\n", csv.QUOTE_ALL),
)
_STRONG_DIGITS = 7


# A letter directly before a number, or joined to it, makes the number part of a code.
_JOINED = re.compile(r"[^\W\d_][\-_#]?$")
_TOKEN = re.compile(r"[^\W_]+")
_MAX_TOKENS = 4  # the longest run of parts that is compared as one identifier inside a value


def _north_american(plain: str) -> set[str]:
    """The same number with and without the country code."""
    forms = {plain}
    if plain.isdigit() and len(plain) == 10:
        forms.add("1" + plain)
    if plain.isdigit() and len(plain) == 11 and plain.startswith("1"):
        forms.add(plain[1:])
    return forms


class Matcher:
    def __init__(self, wanted: str, key: bytes) -> None:
        # The second part is there only for an identifier with letters and digits.
        self._wanted, _, self._digits = wanted.partition(".")
        self._key = key

    def _is(self, plain: str, wanted: str) -> bool:
        return any(subject_hash(form, self._key) == wanted for form in _north_american(plain) if form)

    def value(self, text: str) -> bool:
        """The whole value is the identifier, with or without a North American country code."""
        return self._is(normalise(text), self._wanted)

    def _found(self, text: str) -> Iterator[tuple[str, bool]]:
        """The emails and phone numbers inside a text, and whether each is joined to letters."""
        position = 0
        for found in identifiers_in(text):
            at = text.find(found, position)
            if "@" not in found and at >= 0:
                position = at + len(found)
                yield found, bool(_JOINED.search(text[:at]))
            else:
                yield found, False

    def outside(self, text: str) -> bool:
        """Outside a personal-data column a short number is too likely to be something else."""
        strong = "@" in text or len(digits_of(text)) >= _STRONG_DIGITS
        return (strong and self.value(text)) or any(
            not joined and self.value(found) for found, joined in self._found(text)
        )

    def doubtful(self, text: str) -> bool:
        """It may be the identifier, or somebody else's that shares part of it."""
        if "@" in text or self.value(text):
            return False
        lettered = any(c.isalpha() for c in text)
        digits = digits_of(text)
        if lettered and digits and self._is(digits, self._wanted):
            return True
        if not self._digits:
            return False
        if not lettered:
            return bool(digits) and self._is(digits, self._digits)
        tokens = _TOKEN.findall(text.casefold())
        for start in range(len(tokens)):
            for end in range(start + 1, min(start + _MAX_TOKENS, len(tokens)) + 1):
                part = "".join(tokens[start:end])
                mixed = any(c.isalpha() for c in part) and any(c.isdigit() for c in part)
                if mixed and subject_hash(part, self._key) == self._wanted:
                    return True
        return False

    def doubtful_outside(self, text: str) -> bool:
        strong = len(digits_of(text)) >= _STRONG_DIGITS
        return (strong and self.doubtful(text)) or any(
            joined and self.value(found) for found, joined in self._found(text)
        )


_DOUBT = "a value may be the identifier written another way, or somebody else's"


@dataclass(frozen=True)
class Columns:
    """What the contract of an object says, or the union of all contracts for one without."""

    personal: frozenset[str]
    contracted: frozenset[str]  # loaded into curated, so never blanked here
    known: bool = True


@dataclass(frozen=True)
class Examined:
    holds: bool = False
    records: int = 0  # records blanked in ``encode``
    encode: Callable[[int], bytes | None] | None = None  # None: nothing to rewrite
    problem: str = ""  # why a person has to look


def _leaves(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for name, inner in value.items():
            yield str(name)
            yield from _leaves(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _leaves(inner)
    elif isinstance(value, bytes):
        yield value.decode("utf-8", "replace")
    elif value is not None and not isinstance(value, bool):
        yield str(value)


@dataclass
class _Findings:
    matcher: Matcher
    columns: Columns
    holds: bool = False
    records: int = 0
    problem: str = ""

    def record(self, cells: list[tuple[str, Any]]) -> set[int]:
        """The positions to blank in one record of (column, value) pairs."""
        blank: set[int] = set()
        personal = {i for i, (name, _) in enumerate(cells) if name in self.columns.personal}
        doubts: dict[int, str] = {}
        for position, (name, value) in enumerate(cells):
            if self.matcher.outside(name):
                self.leave("the identifier is a column name")
            elif self.matcher.doubtful_outside(name):
                self.leave(_DOUBT, holds=False)
            leaves = list(_leaves(value))
            # A short value counts where it is personal data, or where no contract says what it is.
            here = position in personal or not self.columns.known
            doubtful = self.matcher.doubtful if here else self.matcher.doubtful_outside
            if any(doubtful(x) for x in leaves):
                named = name in self.columns.personal or name in self.columns.contracted
                doubts[position] = f"{_DOUBT} (column {name})" if named else _DOUBT
            if position in personal and any(self.matcher.value(x) or self.matcher.outside(x) for x in leaves):
                blank |= personal
            elif any(self.matcher.outside(x) for x in leaves):
                if name in self.columns.contracted:
                    self.leave(f"the identifier is in the loaded column {name}")
                else:
                    blank.add(position)
            elif not self.columns.known and any(self.matcher.value(x) for x in leaves):
                self.leave("a short value may be the identifier, and no contract says what it is", holds=False)
        if blank:
            self.holds, self.records = True, self.records + 1
        for position, problem in doubts.items():
            if position not in blank:
                self.leave(problem, holds=False)
        return blank

    def leave(self, problem: str, holds: bool = True) -> None:
        self.holds = self.holds or holds
        self.problem = self.problem or problem

    def doubt(self, texts: Iterator[str] | list[str]) -> None:
        """Name, without holding, text that is not a record and only resembles the identifier."""
        if any(self.matcher.doubtful_outside(x) for x in texts):
            self.leave(_DOUBT, holds=False)

    def result(self, encode: Callable[[int], bytes | None]) -> Examined:
        return Examined(self.holds, self.records, encode if self.records else None, self.problem)


def _unrepeated(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A repeated name would hide its earlier value from the search."""
    if len({name for name, _ in pairs}) != len(pairs):
        raise ValueError("repeated name")
    return dict(pairs)


def _blank(row: dict[str, Any], found: _Findings) -> None:
    cells = list(row.items())
    for position in found.record(cells):
        name, value = cells[position]
        row[name] = "" if isinstance(value, (str, dict, list)) else None


def _csv(data: bytes, found: _Findings) -> Examined:
    text = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="")
    reader = csv.reader(text, strict=True)
    header = next(reader, [])
    if any(found.matcher.outside(name) for name in header):
        found.leave("the identifier is in the header")
    found.doubt(header)
    rows: list[list[str]] = []
    for cells in reader:
        rows.append(cells)
        if cells and len(cells) != len(header):
            found.leave("it has ragged rows", holds=any(found.matcher.outside(c) for c in cells))
            found.doubt(cells)
        elif cells:
            # By position, so that a repeated column name hides nothing.
            for position in found.record(list(zip(header, cells, strict=True))):
                cells[position] = ""

    def encode(variant: int) -> bytes | None:
        if variant >= len(_CSV_STYLES):
            return None
        terminator, quoting = _CSV_STYLES[variant]
        out = io.StringIO()
        writer = csv.writer(out, lineterminator=terminator, quoting=quoting)
        writer.writerow(header)
        writer.writerows(rows)
        return out.getvalue().encode("utf-8")

    return found.result(encode)


def _jsonl(data: bytes, found: _Findings) -> Examined:
    lines = data.decode("utf-8").split("\n")
    for number, line in enumerate(lines):
        if not line.strip():
            continue
        before = found.records
        try:
            row = json.loads(line, object_pairs_hook=_unrepeated)
        except (ValueError, RecursionError):
            found.leave("a line is not readable JSON", holds=found.matcher.outside(line))
            found.doubt([line])
            continue
        if not isinstance(row, dict):
            if any(found.matcher.outside(x) for x in _leaves(row)):
                found.leave("the identifier is in a line that is not a record")
            found.doubt(_leaves(row))
        else:
            _blank(row, found)
            if found.records > before:
                lines[number] = json.dumps(row, sort_keys=True, separators=(",", ":"))
    return found.result(lambda variant: ("\n".join(lines) + "\n" * variant).encode("utf-8"))


def _document(data: bytes, found: _Findings) -> Examined:
    body = json.loads(data.decode("utf-8"), object_pairs_hook=_unrepeated)
    if any(found.matcher.outside(x) for x in _leaves(body)):
        found.leave("the identifier is in a JSON document, which is not rewritten")
    found.doubt(_leaves(body))
    return found.result(lambda _: None)


def _parquet(key: str, data: bytes, found: _Findings) -> Examined:
    rows = [dict(row) for row in read_change_file(key, data, "deletion").rows]
    for row in rows:
        _blank(row, found)

    def encode(variant: int) -> bytes | None:
        return write_change_file(".parquet", rows) if variant == 0 else None

    return found.result(encode)


def examine(key: str, data: bytes, matcher: Matcher, columns: Columns) -> Examined:
    if not data:
        return Examined()
    found = _Findings(matcher, columns)
    suffix = key.rsplit("/", 1)[-1].rpartition(".")[2].lower()
    try:
        if suffix == "parquet":
            return _parquet(key, data, found)
        read = {"csv": _csv, "jsonl": _jsonl, "json": _document}.get(suffix)
        if read is None:
            return Examined(problem="it cannot be searched: unknown file type")
        if b"\x00" in data:
            return Examined(problem="it cannot be searched: it is not UTF-8 text")
        return read(data, found)
    except UnicodeDecodeError:
        return Examined(problem="it cannot be searched: it is not UTF-8 text")
    except (ValueError, RecursionError, csv.Error):
        return Examined(found.holds, problem="it cannot be searched: it could not be parsed")
    except DomainError as exc:  # no Parquet reader, or a file it rejects
        return Examined(problem=f"it cannot be searched: {exc.code}")


def names_the_person(key: str, matcher: Matcher) -> bool:
    """A file may be named after a phone number or an email address."""
    parts = (part.rpartition(".")[0] or part for part in re.split(r"[/=]", key))
    return any(matcher.outside(part) or matcher.doubtful_outside(part) for part in parts)
