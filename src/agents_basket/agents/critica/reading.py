"""Reading the source code itself, line by line and use by use.

Left to choose what to open, a model may look at very little. Here code decides what is read, so
that every line is seen, or the critique says which files were not.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import IntEnum

from ...core import ModelTask, RunContext, TaskFailed
from . import prompts
from .models import Category, CloseNotes, CritiqueRequest, DraftFinding, Traced, Use
from .source import Source

CATEGORIES = (Category.CORRECTNESS, Category.SECURITY, Category.EFFICIENCY)
PART_LINES = 500
"""How much code one reading covers line by line. With more, a model starts to skim."""
USE_LINES = 1500
"""How much code comes with a group of uses. The model can open the rest."""
USES_TOGETHER = 4
MAX_USES = 24
FIRST_LINES = (PART_LINES // 2, PART_LINES, PART_LINES // 4)
"""Where the first piece of a long file ends, in each round of looking once more. The borders move,
so that what was at the edge of a part gets to the middle."""
READERS = 6
"""How many work at the same time."""
LEAST_SHARE = 0.09
"""A reading does not start with less of the budget than this, as it could not finish."""


class Way(IntEnum):
    """Ways to read, in the order in which they are paid for."""

    LINES = 1
    USES = 2
    FLOWS = 3
    ONCE_MORE = 4


NAMES = {
    Way.LINES: "read closely",
    Way.USES: "read by use",
    Way.FLOWS: "read again",
    Way.ONCE_MORE: "read once more",
}
HOW = {
    Way.LINES: prompts.CLOSELY,
    Way.USES: prompts.BY_USE,
    Way.FLOWS: prompts.AGAIN,
    Way.ONCE_MORE: f"{prompts.CLOSELY}\n\n{prompts.ONCE_MORE}",
}


@dataclass(frozen=True)
class Part:
    files: list[str]
    code: str


@dataclass
class Job:
    way: Way
    part: Part
    uses: list[Use] = field(default_factory=list)
    tried_usd: float = 0.0
    """What was not enough last time."""


class Reader:
    def __init__(
        self, context: RunContext, source: Source, request: CritiqueRequest, budget_usd: float
    ) -> None:
        self.context = context
        self.source = source
        self.request = request
        self.wanted = [c for c in CATEGORIES if c in request.categories]
        self.files = source.map.source_files() if self.wanted else []
        self.most_usd = self.least_usd = budget_usd * LEAST_SHARE
        self.dearest_usd = 0.0
        self.brief = ""
        self.waiting: list[Job] = []
        self.given_up: list[Job] = []
        self.total = self.finished = 0
        self.usable = True
        self.findings: list[DraftFinding] = []
        self.followed: list[Traced] = []
        self.checked: list[tuple[set[str], Traced]] = []
        """The same, with the files that were being read."""
        self.rounds = 0
        self.known_before = 0
        self.failures: set[str] = set()

    @property
    def has_work(self) -> bool:
        return bool(self.files)

    def prepare(self, brief: str, core_files: list[str], uses: list[Use]) -> None:
        """Plan the readings. Files that matter most come first, in case the money runs out."""
        if not self.files:
            return
        self.brief = brief
        self.files.sort(
            key=lambda path: core_files.index(path) if path in core_files else len(core_files)
        )
        parts = parts_of(self.files, self.source)
        self.waiting = [
            *(Job(Way.LINES, part) for part in parts),
            *self._by_use(uses, core_files),
            *(Job(Way.FLOWS, part) for part in parts),
            *self._next_round(),
        ]
        self.total = len(self.waiting)
        self.context.progress(
            f"Reading {len(self.files)} source files line by line, then in up to three other ways, "
            f"in {self.total} steps at most. The budget decides how many. This can take several "
            "minutes."
        )

    def _next_round(self) -> list[Job]:
        first = FIRST_LINES[self.rounds]
        self.rounds += 1
        return [Job(Way.ONCE_MORE, p) for p in parts_of(self.files, self.source, first=first)]

    def _look_further(self) -> bool:
        """Plan another round, as long as the last one still found something."""
        titles = len({finding.title for finding in self.findings})
        fruitful, self.known_before = titles > self.known_before, titles
        if not fruitful or self.rounds == len(FIRST_LINES):
            return False
        self.waiting = self._next_round()
        self.total += len(self.waiting)
        self.context.progress(
            "There is money left, so looking for cases that nobody checked, in "
            f"{len(self.waiting)} more steps at most."
        )
        return True

    def _by_use(self, uses: list[Use], core_files: list[str]) -> list[Job]:
        """Uses that the same file carries out are followed together, as they may collide."""
        known, main = self.source.map.files, set(self.files)
        groups: dict[str, list[tuple[Use, list[str]]]] = {}
        for use in uses[:MAX_USES]:
            files = [path for path in dict.fromkeys(use.files) if path in known]
            files = files or [path for path in core_files if path in main][:3]
            if main.intersection(files):
                groups.setdefault(files[0], []).append((use, files))
        jobs = []
        for group in groups.values():
            for start in range(0, len(group), USES_TOGETHER):
                some = group[start : start + USES_TOGETHER]
                files = list(dict.fromkeys(path for _, paths in some for path in paths))
                room, shown = USE_LINES, []
                for path in files:
                    if known[path] <= room:
                        shown.append(path)
                        room -= known[path]
                code = "\n\n".join(_numbered(path, self.source) for path in shown)
                rest = [path for path in files if path not in shown]
                if rest:
                    code += "\n\nToo long to show here, so open them: " + ", ".join(rest)
                jobs.append(Job(Way.USES, Part(files, code), [use for use, _ in some]))
        return jobs

    async def read(self, pool_usd: float) -> None:
        """Do as many of the waiting readings as `pool_usd` pays for."""
        pool = pool_usd
        later: list[Job] = []
        first = 0  # How many first readings are under way.

        async def work(job: Job, limit: float) -> None:
            nonlocal pool, first
            context = self.context.child(limit)
            try:
                notes = await context.ask(self._task(job), limit)
            except TaskFailed as error:
                self.failures.add(str(error))
                self.usable = self.usable and bool(error.cost_usd)
                if error.out_of_budget and not job.tried_usd:
                    job.tried_usd = limit
                    later.append(job)
                else:
                    self.given_up.append(job)
                if job.way is Way.LINES:
                    # Reading everything once comes before reading anything twice.
                    later.extend(j for j in self.waiting if j.way > Way.USES)
                    self.waiting = [j for j in self.waiting if j.way <= Way.USES]
            else:
                self.finished += 1
                self.findings += [f for f in notes.findings if f.category in self.wanted]
                self.followed += notes.traced
                self.checked += [(set(job.part.files), traced) for traced in notes.traced]
                self.context.progress(f"Finished {self.finished} of {self.total} steps.")
                # Now that the price is known, less has to be held back for each.
                self.dearest_usd = max(self.dearest_usd, context.budget.spent_usd)
                self.least_usd = min(self.most_usd, 3 * self.dearest_usd)
            first -= job.way is Way.LINES
            pool += limit - context.budget.spent_usd

        running: set[asyncio.Task[None]] = set()
        while True:
            while self.waiting and self.usable and len(running) < READERS:
                job = self.waiting[0]
                # Trying again with the same money would fail in the same way.
                needed = max(self.least_usd, job.tried_usd * 1.5)
                # Later ways build on the first, and may only have what it does not need.
                if needed > pool or (first and job.way > Way.USES):
                    break
                limit = max(needed, pool / len(self.waiting))
                self.waiting.pop(0)
                pool -= limit
                first += job.way is Way.LINES
                running.add(asyncio.create_task(work(job, limit)))
            if not running:
                done_all = not (self.waiting or later or self.given_up)
                if done_all and self.has_work and self.least_usd <= pool and self._look_further():
                    continue
                break
            done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        self.waiting = sorted([*self.waiting, *later], key=lambda job: job.way)

    def _task(self, job: Job) -> ModelTask[CloseNotes]:
        brief = self.brief
        if job.way > Way.USES:
            files = set(job.part.files)
            checked = {(t.what, t.case): t for seen, t in self.checked if seen & files}
            brief = prompts.with_checked(brief, list(checked.values()))
            brief = prompts.with_known(brief, list(dict.fromkeys(f.title for f in self.findings)))
        prompt = (
            prompts.with_uses(brief, job.uses, job.part.code)
            if job.uses
            else prompts.with_code(brief, job.part.code)
        )
        return ModelTask(
            name=NAMES[job.way],
            instructions=prompts.close_instructions(
                HOW[job.way], self.wanted, self.request.strictness, self.request.min_level
            ),
            prompt=prompt,
            output_type=CloseNotes,
            workspace=self.source.folder,
            thorough=True,
        )

    def gaps(self) -> list[str]:
        missed = [*self.given_up, *self.waiting]
        gaps = []
        unread = list(
            dict.fromkeys(p for job in missed if job.way is Way.LINES for p in job.part.files)
        )
        if unread:
            gaps.append(
                f"{len(unread)} of {len(self.files)} source files were not fully read line by "
                f"line: {_some(unread)}. Raise the budget, or choose files with --path."
            )
        uses = [use.what for job in missed for use in job.uses]
        if uses:
            gaps.append(f"Uses that were not checked one by one: {_some(uses)}.")
        return gaps


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")


def _numbered(path: str, source: Source, start: int = 0, end: int | None = None) -> str:
    text = (source.folder / path).read_text(encoding="utf-8", errors="replace")
    piece = text.splitlines()[start:end]
    numbered = "\n".join(f"{n}\t{line}" for n, line in enumerate(piece, start + 1))
    return f"=== {path}, from line {start + 1} ===\n{numbered}"


def parts_of(files: list[str], source: Source, first: int = PART_LINES) -> list[Part]:
    """The files with line numbers, in parts that are short enough to read with care.

    `first` is the most lines that the first piece of a long file may have."""
    parts: list[Part] = []
    names: list[str] = []
    blocks: list[str] = []
    room = PART_LINES

    def close() -> None:
        nonlocal room
        if blocks:
            parts.append(Part(list(names), "\n\n".join(blocks)))
        names.clear()
        blocks.clear()
        room = PART_LINES

    for path in files:
        text = (source.folder / path).read_text(encoding="utf-8", errors="replace")
        length = len(text.splitlines())
        if length > room:
            close()
        borders = [0, length]
        if length > PART_LINES:
            borders = [0, *range(first, length, PART_LINES), length]
        for start, end in zip(borders, borders[1:], strict=False):
            if end - start > room:
                close()
            names.append(path)
            blocks.append(_numbered(path, source, start, end))
            room -= end - start
    close()
    return parts
