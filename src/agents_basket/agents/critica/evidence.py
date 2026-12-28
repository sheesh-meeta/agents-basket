"""Checks a finding's evidence against the source without using a model."""

from __future__ import annotations

import re
from bisect import bisect_right
from pathlib import Path

from .models import DraftFinding, Evidence, EvidenceKind
from .source import Source

MIN_QUOTE_LENGTH = 4
LINE_NUMBER = re.compile(r"^\s*\d+(?:\t|→)", re.MULTILINE)


def check_evidence(finding: DraftFinding, source: Source) -> DraftFinding | None:
    """Keep only evidence that is really there, with corrected lines. None if nothing is left."""
    checked = [good for item in finding.evidence if (good := _check(item, source)) is not None]
    return finding.model_copy(update={"evidence": checked}) if checked else None


def _check(item: Evidence, source: Source) -> Evidence | None:
    path = _project_path(item.path, source)
    if item.kind is EvidenceKind.OBSERVATION:
        known = path in ("", *source.map.files, *source.map.withheld, *source.map.skipped)
        if not item.text.strip():
            return None
        if known or (source.folder / path).is_dir():
            return item.model_copy(update={"path": path, "line": 0})
        return None
    if path not in source.map.files:
        return None
    line = find_quote(item.text, source.folder / path, near=item.line)
    return None if line is None else item.model_copy(update={"path": path, "line": line})


def _project_path(path: str, source: Source) -> str:
    """Models sometimes give the full path of the copy, or start with './'."""
    return path.strip().removeprefix(f"{source.folder}/").removeprefix("./").rstrip("/")


def find_quote(quote: str, file: Path, near: int) -> int | None:
    """The line where the quote starts, ignoring differences in spacing."""
    text = file.read_text(encoding="utf-8", errors="replace")
    wanted = " ".join(quote.split())
    if len(wanted) < MIN_QUOTE_LENGTH:
        return None

    # Join all words with single spaces and remember where each line begins in the result.
    starts: list[int] = []
    numbers: list[int] = []
    pieces: list[str] = []
    length = 0
    for number, line in enumerate(text.splitlines(), start=1):
        words = " ".join(line.split())
        if words:
            starts.append(length)
            numbers.append(number)
            pieces.append(words)
            length += len(words) + 1
    flat = " ".join(pieces)

    found = _lines(flat, wanted, starts, numbers)
    if not found:
        # The file viewer shows line numbers, which can end up in a copied quote.
        without_numbers = " ".join(LINE_NUMBER.sub("", quote).split())
        if len(without_numbers) >= MIN_QUOTE_LENGTH:
            found = _lines(flat, without_numbers, starts, numbers)
    return min(found, key=lambda line: abs(line - near)) if found else None


def _lines(flat: str, wanted: str, starts: list[int], numbers: list[int]) -> list[int]:
    found = []
    position = flat.find(wanted)
    while position != -1:
        found.append(numbers[bisect_right(starts, position) - 1])
        position = flat.find(wanted, position + 1)
    return found
