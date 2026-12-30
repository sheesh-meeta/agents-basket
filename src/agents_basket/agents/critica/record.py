"""Critica's memory of a project: what it found, what was fixed, and what the author accepted.

It lives in the project, so it travels with the code. `.critica/record.json` is the memory itself,
and `CRITICA.md` shows it to people. Only this module writes them. The model never does.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .evidence import check_evidence
from .models import (
    Confidence,
    DraftFinding,
    EvidenceKind,
    Finding,
    Level,
    Recheck,
    RecheckResult,
    Settled,
    Stage,
)
from .report import LEVEL_MARK, bullets, folded, place, table_row
from .source import RECORD_FILE, RECORD_FOLDER, Source, SourceError, current_commit

MARK = "<!-- Written by Critica. Changes made here are overwritten. -->"


SHOWN_VERSIONS = 5
SHOWN_FIXES = 10
REMEMBERED_FOR = 10
"""Fixed findings are forgotten after this many versions, so that the record stays small."""


class State(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    FIXED = "fixed"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Event(_Model):
    version: int
    state: State
    level: Level
    note: str = ""


class Issue(_Model):
    """One problem, followed over time under the same number."""

    number: int
    state: State = State.OPEN
    finding: DraftFinding
    reason: str = Field(default="", description="Why the author accepted it.")
    code_was_removed: bool = Field(
        default=False, description="It was fixed by removing the quoted code, which could return."
    )
    history: list[Event] = Field(default_factory=list)

    def note(self, version: int, text: str = "") -> None:
        event = Event(version=version, state=self.state, level=self.finding.level, note=text)
        last = self.history[-1] if self.history else None
        if text or last is None or (last.state, last.level) != (event.state, event.level):
            self.history.append(event)


class Version(_Model):
    number: int
    date: str
    stage: Stage | None
    commit: str
    model: str
    cost_usd: float
    scope: list[str]
    case_against: str
    new: int
    fixed: int
    open: int


class Record(_Model):
    format: Literal[1] = 1
    versions: list[Version] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    last_number: int = Field(default=0, description="So that no number is ever used twice.")

    @property
    def next_version(self) -> int:
        return len(self.versions) + 1

    def with_state(self, state: State) -> list[Issue]:
        return [issue for issue in self.issues if issue.state is state]

    def find(self, number: int) -> Issue:
        for issue in self.issues:
            if issue.number == number:
                return issue
        raise SourceError(f"There is no finding {number} on record.")

    def add(self, finding: Finding) -> Issue:
        used = [self.last_number, *(issue.number for issue in self.issues)]
        self.last_number = max(used) + 1
        issue = Issue(number=self.last_number, finding=as_draft(finding))
        self.issues.append(issue)
        return issue

    def forget_old_fixes(self) -> None:
        self.last_number = max([self.last_number, *(issue.number for issue in self.issues)])
        oldest = len(self.versions) - REMEMBERED_FOR
        self.issues = [
            issue
            for issue in self.issues
            if issue.state is not State.FIXED or issue.history[-1].version > oldest
        ]


def as_draft(finding: DraftFinding) -> DraftFinding:
    return DraftFinding(**{name: getattr(finding, name) for name in DraftFinding.model_fields})


def open_record(folder: Path) -> Record:
    """Read the record, or start one. Fails if it could not be saved later."""
    if (folder / RECORD_FOLDER).is_symlink() or not os.access(folder, os.W_OK):
        raise SourceError(f"Critica cannot keep its record in {folder}. Use --no-record.")
    file = folder / RECORD_FOLDER / "record.json"
    page = folder / RECORD_FILE
    if not file.exists():
        if page.exists() and MARK not in page.read_text(encoding="utf-8", errors="replace"):
            raise SourceError(
                f"{page} was not written by Critica, so it will not be replaced. Rename it, or use "
                "--no-record."
            )
        return Record()
    try:
        return Record.model_validate_json(file.read_bytes())
    except (ValidationError, OSError) as error:
        raise SourceError(
            f"{file} cannot be read. Restore it, or delete it to start again."
        ) from error


def save_record(record: Record, folder: Path) -> None:
    (folder / RECORD_FOLDER).mkdir(exist_ok=True)
    _replace(folder / RECORD_FOLDER / "record.json", record.model_dump_json(indent=2) + "\n")
    _replace(folder / RECORD_FILE, record_page(record))


def _replace(file: Path, text: str) -> None:
    """Swap the file in one step. If it is a link, this replaces the link, not what it leads to."""
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=file.parent, prefix=".critica-", delete=False
    ) as new:
        new.write(text)
    os.chmod(new.name, 0o644)
    os.replace(new.name, file)


def accept(folder: Path, number: int, reason: str) -> Issue:
    """The author decides to live with a finding. Later critiques test whether the reason holds."""
    record = open_record(folder)
    issue = record.find(number)
    if issue.state is State.FIXED:
        raise SourceError(f"Finding {number} is already fixed.")
    issue.state = State.ACCEPTED
    issue.reason = " ".join(reason.split())
    issue.note(len(record.versions), f"Accepted: {issue.reason}")
    save_record(record, folder)
    return issue


def restart(folder: Path) -> Path | None:
    """Put the record away and begin again at version 1. Returns where the old one went."""
    record = open_record(folder)
    if not record.versions:
        return None
    memory = folder / RECORD_FOLDER
    day = record.versions[-1].date
    names = [f"record-until-{day}.json", *(f"record-until-{day}-{n}.json" for n in range(2, 100))]
    old = next(memory / name for name in names if not (memory / name).exists())
    os.replace(memory / "record.json", old)
    (folder / RECORD_FILE).unlink(missing_ok=True)
    return old


def settle(issue: Issue, answer: Recheck | None, source: Source, version: int) -> str:
    """Decide what an earlier finding is now. The model proposes, and the source has to agree.

    Nothing is closed or reopened on the model's word alone. Returns a note for the report.
    """
    quotes = [item for item in issue.finding.evidence if item.kind is EvidenceKind.QUOTE]
    there = check_evidence(issue.finding.model_copy(update={"evidence": quotes}), source)
    all_gone = bool(quotes) and there is None

    if issue.state is State.FIXED:
        if issue.code_was_removed and there and len(there.evidence) == len(quotes):
            issue.state, issue.code_was_removed = State.OPEN, False
            return _noted(issue, version, "It came back: the code that was removed is there again.")
        return ""
    if answer is None:
        return ""

    proof = check_evidence(issue.finding.model_copy(update={"evidence": answer.evidence}), source)
    shown = [item for item in proof.evidence if item.kind is EvidenceKind.QUOTE] if proof else []
    if answer.result is RecheckResult.FIXED:
        if not (all_gone or shown):
            return "" if issue.state is State.ACCEPTED else "It may be fixed, but no code shows it."
        issue.state, issue.code_was_removed = State.FIXED, all_gone
        return _noted(issue, version, answer.note)
    if issue.state is State.ACCEPTED:
        if answer.result is RecheckResult.REASON_HOLDS or not shown:
            return ""
        issue.state = State.OPEN
        _refresh(issue, answer, shown)
        return _noted(issue, version, f'You accepted this because "{issue.reason}". {answer.note}')
    if there:
        # Lines may have moved since the last version.
        issue.finding = issue.finding.model_copy(update={"evidence": there.evidence})
    _refresh(issue, answer, [] if there else shown)
    issue.note(version)
    return ""


def _refresh(issue: Issue, answer: Recheck, evidence: list) -> None:
    changes: dict = {"level": answer.level}
    if evidence:
        changes["evidence"] = evidence
    issue.finding = issue.finding.model_copy(update=changes)


def _noted(issue: Issue, version: int, text: str) -> str:
    issue.note(version, text)
    return text


def as_finding(issue: Issue, *, checked: bool, note: str, was: Level) -> Finding:
    return Finding(
        **issue.finding.model_dump(),
        challenged=checked,
        number=issue.number,
        since=issue.history[0].version if issue.history else None,
        was=None if was is issue.finding.level else was,
        note=note,
    )


def settled(issue: Issue) -> Settled:
    note = issue.reason if issue.state is State.ACCEPTED else issue.history[-1].note
    return Settled(number=issue.number, title=issue.finding.title, note=note)


def close_version(
    record: Record, folder: Path, *, stage: Stage | None, model: str, cost_usd: float,
    scope: list[str], case_against: str, new: int, fixed: int,
) -> None:  # fmt: skip
    record.versions.append(
        Version(
            number=record.next_version,
            date=datetime.now(UTC).date().isoformat(),
            stage=stage,
            commit=current_commit(folder),
            model=model,
            cost_usd=cost_usd,
            scope=scope,
            case_against=case_against,
            new=new,
            fixed=fixed,
            open=len(record.with_state(State.OPEN)),
        )
    )
    record.forget_old_fixes()


def record_page(record: Record) -> str:
    """The record as Markdown: where the project stands, and how it got there."""
    lines = [MARK, "", "# Critica's record of this project", ""]
    if record.versions and record.versions[-1].case_against:
        lines += [f"> {' '.join(record.versions[-1].case_against.split())}", ""]
    if record.versions:
        lines += [
            "| Version | Date | Stage | Commit | New | Fixed | Open | Looked at |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for one in reversed(record.versions[-SHOWN_VERSIONS:]):
            looked_at = "; ".join(one.scope) or "Everything"
            cells = [one.number, one.date, one.stage or "", one.commit, one.new, one.fixed]
            lines.append(table_row([*map(str, cells), str(one.open), looked_at]))
        lines.append("")
        if (earlier := len(record.versions) - SHOWN_VERSIONS) > 0:
            lines += [f"{earlier} earlier versions are in `{RECORD_FOLDER}`.", ""]

    waiting = sorted(
        record.with_state(State.OPEN), key=lambda i: (i.finding.level.rank, _doubt(i), i.number)
    )
    lines += [f"## Open ({len(waiting)})", ""]
    if waiting:
        lines += ["| # | Urgency | Problem | Where | Since |", "| --- | --- | --- | --- | --- |"]
        for issue in waiting:
            level = issue.finding.level
            where = place(issue.finding)
            since = f"Version {issue.history[0].version}"
            lines.append(
                table_row(
                    [
                        str(issue.number),
                        f"{LEVEL_MARK[level]} {level.title}",
                        issue.finding.title,
                        f"`{where}`" if where else "",
                        since,
                    ]
                )
            )
        lines.append("")
        for issue in waiting:
            finding = issue.finding
            if finding.level not in (Level.FIX_NOW, Level.FIX_SOON) and len(issue.history) < 2:
                continue  # The table says enough about what can wait.
            lines += folded(
                f"{issue.number}. {finding.title}",
                [finding.impact, "", f"**Fix:** {finding.what_to_do}", "", *_story(issue)],
            )
    if chosen := record.with_state(State.ACCEPTED):
        lines += [f"## Accepted ({len(chosen)})", ""]
        lines += ["Critica tests these reasons again in every version.", ""]
        lines += ["| # | Problem | Reason |", "| --- | --- | --- |"]
        lines += [table_row([str(i.number), i.finding.title, i.reason]) for i in chosen]
        lines.append("")
    if fixed := record.with_state(State.FIXED):
        fixed.sort(key=lambda issue: issue.history[-1].version)
        latest = fixed[-SHOWN_FIXES:]
        lines += ["## Fixed lately", ""]
        lines += ["| # | Problem | Version | What changed |", "| --- | --- | --- | --- |"]
        for issue in reversed(latest):
            last = issue.history[-1]
            cells = [str(issue.number), issue.finding.title, str(last.version), last.note]
            lines.append(table_row(cells))
        lines.append("")
    lines += [
        'To accept a finding, run `critica accept NUMBER --because "your reason"`. After a rewrite '
        "or a change of goal, run `critica restart`.",
        "",
    ]
    return "\n".join(lines)


def _doubt(issue: Issue) -> int:
    return list(Confidence).index(issue.finding.confidence)


def _story(issue: Issue) -> list[str]:
    """How the finding changed, if it did."""
    if len(issue.history) < 2:
        return []
    told = [
        f"Version {event.version}: {event.level.title.lower()}, {event.state.value}. {event.note}"
        for event in issue.history
    ]
    return [*bullets([line.strip() for line in told]), ""]
