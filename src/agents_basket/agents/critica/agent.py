"""Critica's steps: map, understand, criticize, challenge, combine, rank."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from ...core import ModelTask, RunContext, TaskFailed
from . import prompts
from .evidence import check_evidence
from .models import (
    Category,
    CloseNotes,
    Confidence,
    CriticNotes,
    Critique,
    CritiqueRequest,
    DraftFinding,
    Dropped,
    Evidence,
    EvidenceKind,
    Finding,
    Level,
    Overlaps,
    Recheck,
    Rechecks,
    Ruling,
    Settled,
    SkepticNotes,
    Strictness,
    Understanding,
)
from .record import (
    Issue,
    Record,
    State,
    as_draft,
    as_finding,
    close_version,
    open_record,
    save_record,
    settle,
    settled,
)
from .report import count_findings
from .source import Source, SourceError, open_source

UNDERSTAND_SHARE = 0.15
CRITICIZE_SHARE = 0.3
CLOSE_SHARE = 0.3
COMBINE_SHARE = 0.05
# Kept for challenging when unread code is given the money that others left over.
CHALLENGE_SHARE = 0.2
"""Shares of the budget. Challenging gets the rest, plus whatever the earlier steps left over."""

QUICK_SHARE = 0.5
"""How much of what is left a second, short try may use. Challenging needs the other half."""

PART_LINES = 500
"""How much code one close reading covers. With more, a model starts to skim."""
LEAST_CLOSE_SHARE = 0.09
"""A close reading does not start with less of the budget than this, as it could not finish."""
CLOSE_READERS = 6
"""How many work at the same time."""
CLOSE_CATEGORIES = (Category.CORRECTNESS, Category.SECURITY, Category.EFFICIENCY)
MAX_BATCH = 8
"""How many findings one skeptic tests."""

MAX_EVIDENCE = 4
"""How much evidence a finding keeps after others were joined to it."""


class Critica:
    name = "critica"
    description = "Criticizes a software project or design and ranks what to improve first."

    def __init__(self, judge_model: str | None = None) -> None:
        """`judge_model` tests the findings. A different one from the critics' has other blind
        spots. None means the same model."""
        self.judge_model = judge_model

    async def run(self, request: CritiqueRequest, context: RunContext) -> Critique:
        folder = Path(request.target).expanduser()
        if request.record and ("://" in request.target or not folder.is_dir()):
            raise SourceError("Critica can only keep a record in a local folder.")
        record = open_record(folder) if request.record else None
        opening = open_source(request.target, request.paths, request.since)
        # Cloning and copying can be slow, and other work may share this event loop.
        source = await asyncio.to_thread(opening.__enter__)
        try:
            critique = await _Critique(request, context, source, record, self.judge_model).run()
        finally:
            opening.__exit__(None, None, None)
        if record is not None:
            close_version(
                record,
                folder,
                stage=request.stage,
                model=critique.model,
                cost_usd=critique.cost_usd,
                scope=critique.scope,
                case_against=critique.case_against,
                new=sum(issue.history[0].version == critique.version for issue in record.issues),
                fixed=len(critique.fixed),
            )
            save_record(record, folder)
        return critique


class _Critique:
    def __init__(
        self,
        request: CritiqueRequest,
        context: RunContext,
        source: Source,
        record: Record | None = None,
        judge_model: str | None = None,
    ) -> None:
        self.request = request
        self.context = context
        self.source = source
        self.record = Record() if record is None else record
        self.version = self.record.next_version
        self.budget_usd = context.budget.remaining_usd
        self.spent_before = context.budget.spent_usd
        self.facts = prompts.brief(request, source.map)
        self.judge_model = judge_model
        self.case_against = ""
        self.unfinished: list[tuple[str, list[Category]]] = []
        self.fixed: list[Settled] = []
        self.dropped: list[Dropped] = []
        self.left_out: list[Dropped] = []
        self.not_examined: list[str] = []
        self.failures: set[str] = set()
        # Parts of the source that were not read, with what was already tried for each.
        self.unread: list[tuple[Part, float]] = []

    async def run(self) -> Critique:
        self.context.progress(f"Mapped {len(self.source.map.files)} files.")
        understanding = await self._understand()
        known = [i.finding.title for i in self.record.issues if i.state is not State.FIXED]
        brief = prompts.with_known(
            prompts.with_understanding(self.facts, understanding) if understanding else self.facts,
            known,
        )

        specialists = self._specialists()
        earlier = [issue for issue in self.record.issues if self._covers(issue)]
        self._progress("Criticizing: " + ", ".join(name for name, _ in specialists))
        shares = len(specialists) + any(issue.state is not State.FIXED for issue in earlier)
        limit = self.budget_usd * CRITICIZE_SHARE / shares
        still_open, close, *notes = await asyncio.gather(
            self._recheck(earlier, limit),
            self._read_closely(understanding, brief),
            *(self._criticize(name, wanted, brief, limit) for name, wanted in specialists),
        )
        notes += await self._look_quickly(brief)
        rest = await self._read_the_rest(brief)
        if rest is not None:
            close = (close or []) + rest
        if close is None and all(note is None for note in notes):
            why = "; ".join(sorted(self.failures)) or "the spending limit was reached"
            raise TaskFailed(f"no critic could finish: {why}")

        drafts = [self._with_real_evidence(note.findings) if note else [] for note in notes]
        close = self._with_real_evidence(close or [])
        drafts += [close[i : i + MAX_BATCH] for i in range(0, len(close), MAX_BATCH)]
        batches = [batch for batch in drafts if batch]
        self._progress(f"Challenging {count_findings(sum(map(len, batches)))}")
        for_challenges = self.context.budget.remaining_usd - self.budget_usd * COMBINE_SHARE
        limit = for_challenges / max(1, len(batches))
        challenged = await asyncio.gather(*(self._challenge(batch, limit) for batch in batches))

        found = self._strict_enough([finding for batch in challenged for finding in batch])
        objective = self.request.objective or (understanding.objective if understanding else "")
        findings = rank(await self._combine(objective, still_open + found))
        self._remember(findings)
        return Critique(
            target=self.request.target,
            understanding=understanding
            or Understanding(summary="", objective=objective or "Unknown.", design=""),
            objective_was_inferred=not self.request.objective,
            case_against=self.case_against,
            findings=self._within_filters(findings),
            version=self.version if self.request.record else None,
            fixed=self.fixed,
            accepted=[settled(issue) for issue in self.record.with_state(State.ACCEPTED)],
            left_out=self.left_out,
            dropped=self.dropped,
            not_examined=self.not_examined,
            scope=self._scope(),
            model=self._models(),
            budget_usd=self.budget_usd,
            critica_version=version("agents-basket"),
            cost_usd=round(self._spent(), 4),
        )

    def _covers(self, issue: Issue) -> bool:
        """Whether an earlier finding is inside the filters. The others are left as they are."""
        chosen = self.source.map.chosen
        return issue.finding.category in self.request.categories and (
            chosen is None or any(item.path in chosen for item in issue.finding.evidence)
        )

    async def _recheck(self, earlier: list[Issue], limit_usd: float) -> list[Finding]:
        """Settle each earlier finding, and return the ones that are open."""
        asked = [issue for issue in earlier if issue.state is not State.FIXED]
        answers: dict[int, Recheck] = {}
        if asked:
            listed = [
                {
                    "finding": issue.number,
                    "accepted_because": issue.reason if issue.state is State.ACCEPTED else None,
                    **issue.finding.model_dump(mode="json"),
                }
                for issue in asked
            ]
            try:
                notes = await self.context.ask(
                    ModelTask(
                        name="recheck",
                        instructions=prompts.recheck_instructions(),
                        prompt=prompts.to_recheck(self.facts, listed),
                        output_type=Rechecks,
                        workspace=self.source.folder,
                        model=self.judge_model,
                    ),
                    limit_usd,
                )
                answers = {answer.finding: answer for answer in notes.answers}
            except TaskFailed as error:
                gap = f"{count_findings(len(asked))} from before not checked again: {error}."
                self.not_examined.append(gap)
        still_open = []
        for issue in earlier:
            state, level = issue.state, issue.finding.level
            answer = answers.get(issue.number)
            note = settle(issue, answer, self.source, self.version)
            if issue.state is State.OPEN:
                checked = answer is not None or state is State.FIXED
                still_open.append(as_finding(issue, checked=checked, note=note, was=level))
            elif issue.state is State.FIXED and state is not State.FIXED:
                self.fixed.append(settled(issue))
        return still_open

    def _remember(self, findings: list[Finding]) -> None:
        """Give every finding its number, and put what was learned on record."""
        for place, finding in enumerate(findings, start=1):
            if finding.number:
                issue = self.record.find(finding.number)
                issue.finding = as_draft(finding)
                issue.note(self.version)
            else:
                issue = self.record.add(finding)
                issue.note(self.version)
                finding.number, finding.since = issue.number, self.version
            issue.place = place

    def _models(self) -> str:
        critics = self.context.runtime.model
        if self.judge_model in (None, critics):
            return critics
        return f"{critics}, judged by {self.judge_model}"

    def _spent(self) -> float:
        return self.context.budget.spent_usd - self.spent_before

    def _progress(self, message: str) -> None:
        self.context.progress(f"{message}.")

    def _scope(self) -> list[str]:
        """The filters in use, so that a partial critique never looks like a full one."""
        request = self.request
        scope = []
        if request.focus or request.skip:
            scope.append("Categories: " + ", ".join(c.title for c in request.categories))
        if request.since:
            scope.append(f"Only files changed since {request.since}")
        if request.paths:
            scope.append("Only files matching " + ", ".join(request.paths))
        if request.min_level:
            scope.append(f"Only level '{request.min_level.title}' or more urgent")
        if request.top:
            scope.append(f"Only the {request.top} most urgent")
        return scope

    async def _understand(self) -> Understanding | None:
        self.context.progress("Reading the project.")
        try:
            return await self.context.ask(
                ModelTask(
                    name="understand",
                    instructions=prompts.understand_instructions(),
                    prompt=self.facts,
                    output_type=Understanding,
                    workspace=self.source.folder,
                ),
                self.budget_usd * UNDERSTAND_SHARE,
            )
        except TaskFailed as error:
            if not error.cost_usd:
                raise  # The model could not be used at all, so nothing else would work.
            self.not_examined.append(f"The critics worked without an overview: {error}.")
            return None

    def _specialists(self) -> list[tuple[str, list[Category]]]:
        """Each critic's name and the categories it should cover in this run."""
        focus = self.request.categories
        chosen = [
            (specialist.name, [category for category in specialist.categories if category in focus])
            for specialist in prompts.SPECIALISTS
        ]
        return [(name, wanted) for name, wanted in chosen if wanted]

    async def _read_closely(
        self, understanding: Understanding | None, brief: str
    ) -> list[DraftFinding] | None:
        """Put the source code itself in front of a critic, part by part.

        Left to choose what to open, a model may look at very little. Here the code decides, so
        every line is seen, or the report says which files were not. With money left, a second
        reading follows values and resources instead of functions. None if nothing was read."""
        wanted = [c for c in CLOSE_CATEGORIES if c in self.request.categories]
        files = self.source.map.source_files()
        if not wanted or not files:
            return None
        core = understanding.core_files if understanding else []
        files.sort(key=lambda path: core.index(path) if path in core else len(core))
        parts = parts_of(files, self.source)
        waiting = [(part, again) for again in (False, True) for part in parts]
        self._progress(
            f"Reading {len(files)} source files line by line, in {len(parts)} parts, twice if the "
            "budget allows. This can take several minutes"
        )
        least = self.budget_usd * LEAST_CLOSE_SHARE
        pool = self.budget_usd * CLOSE_SHARE
        findings: list[DraftFinding] = []
        total, finished, usable = len(waiting), 0, True
        dearest = 0.0

        async def read(part: Part, again: bool, limit: float) -> None:
            nonlocal pool, least, dearest, finished, usable
            context = self.context.child(limit)
            try:
                notes = await context.ask(self._reading(part, brief, again), limit)
            except TaskFailed as error:
                if not again:
                    # Only a part that ran out of money is worth trying again.
                    self.unread.append((part, limit if error.out_of_budget else float("inf")))
                    # A first reading of everything comes before a second reading of anything.
                    waiting[:] = [(p, second) for p, second in waiting if not second]
                self.failures.add(str(error))
                usable = usable and bool(error.cost_usd)
            else:
                finished += 1
                findings.extend(f for f in notes.findings if f.category in wanted)
                self._progress(f"Read {finished} of {total} parts")
                # Now that the price of a part is known, less has to be held back for each.
                dearest = max(dearest, context.budget.spent_usd)
                least = min(self.budget_usd * LEAST_CLOSE_SHARE, 3 * dearest)
            pool += limit - context.budget.spent_usd

        running: set[asyncio.Task[None]] = set()
        while running or (waiting and usable and pool >= least):
            while waiting and usable and pool >= least and len(running) < CLOSE_READERS:
                limit = max(least, pool / len(waiting))
                part, again = waiting.pop(0)
                pool -= limit
                running.add(asyncio.create_task(read(part, again, limit)))
            finished_now, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in finished_now:
                task.result()
        self.unread += [(part, 0.0) for part, again in waiting if not again]
        return findings if finished else None

    def _reading(self, part: Part, brief: str, again: bool = False) -> ModelTask[CloseNotes]:
        wanted = [c for c in CLOSE_CATEGORIES if c in self.request.categories]
        return ModelTask(
            name="read again" if again else "read closely",
            instructions=prompts.close_instructions(
                wanted, self.request.strictness, self.request.min_level, again
            ),
            prompt=prompts.with_code(brief, part.code),
            output_type=CloseNotes,
            workspace=self.source.folder,
            thorough=True,
        )

    async def _read_the_rest(self, brief: str) -> list[DraftFinding] | None:
        """Spend what the other critics left over on code that was not read the first time."""
        waiting, self.unread = self.unread, []
        if not waiting:
            return None
        spare = self.context.budget.remaining_usd - self.budget_usd * (
            COMBINE_SHARE + CHALLENGE_SHARE
        )
        findings: list[DraftFinding] = []
        chosen: list[tuple[Part, float]] = []
        left: list[Part] = []
        for part, tried in waiting:
            # Trying again with the same money would fail in the same way.
            limit = max(self.budget_usd * LEAST_CLOSE_SHARE, tried * 1.5)
            if limit <= spare:
                chosen.append((part, limit))
                spare -= limit
            else:
                left.append(part)

        finished = 0

        async def read(part: Part, limit: float) -> None:
            nonlocal finished
            try:
                notes = await self.context.ask(self._reading(part, brief), limit)
            except TaskFailed as error:
                left.append(part)
                self.failures.add(str(error))
            else:
                finished += 1
                findings.extend(f for f in notes.findings if f.category in self.request.categories)

        if chosen:
            count = "1 part" if len(chosen) == 1 else f"{len(chosen)} parts"
            self._progress(f"Reading {count} of the code with the money that was left over")
            share = spare / len(chosen)
            await asyncio.gather(*(read(part, limit + share) for part, limit in chosen))
        unread = dict.fromkeys(path for part in left for path in part.files)
        if unread:
            some = ", ".join(list(unread)[:5]) + (", ..." if len(unread) > 5 else "")
            self.not_examined.append(
                f"{len(unread)} of {len(self.source.map.source_files())} source files were not "
                f"fully read line by line: {some}. Raise the budget, or choose files with --path."
            )
        return findings if finished else None

    async def _look_quickly(self, brief: str) -> list[CriticNotes | None]:
        """A short second try for critics that ran out of money, whose work would else be lost."""
        again, self.unfinished = self.unfinished, []
        if not again:
            return []
        spare = self.context.budget.remaining_usd - self.budget_usd * COMBINE_SHARE
        if spare <= 0:
            for _, wanted in again:
                self.not_examined.append(f"{_covered(wanted)}: the spending limit was reached.")
            return []
        self._progress("Looking quickly where the money ran out")
        limit = spare * QUICK_SHARE / len(again)
        return await asyncio.gather(
            *(self._criticize(name, wanted, brief, limit, quick=True) for name, wanted in again)
        )

    async def _criticize(
        self,
        name: str,
        wanted: list[Category],
        brief: str,
        limit_usd: float,
        *,
        quick: bool = False,
    ) -> CriticNotes | None:
        covered = _covered(wanted)
        instructions = prompts.criticize_instructions(
            wanted, self.request.strictness, self.request.min_level
        )
        if quick:
            instructions += f"\n\n{prompts.QUICK}"
        try:
            notes = await self.context.ask(
                ModelTask(
                    name=f"criticize {name}",
                    instructions=instructions,
                    prompt=brief,
                    output_type=CriticNotes,
                    workspace=self.source.folder,
                ),
                limit_usd,
            )
        except TaskFailed as error:
            if error.out_of_budget and not quick:
                self.unfinished.append((name, wanted))
            else:
                self.not_examined.append(f"{covered}: {error}.")
                self.failures.add(str(error))
            return None
        if quick:
            self.not_examined.append(f"{covered}: only a quick look, to stay within the budget.")
        in_scope = [finding for finding in notes.findings if finding.category in wanted]
        return notes.model_copy(update={"findings": in_scope})

    def _with_real_evidence(self, findings: list[DraftFinding]) -> list[DraftFinding]:
        kept = []
        chosen = self.source.map.chosen
        for finding in findings:
            checked = check_evidence(finding, self.source)
            if checked is None:
                reason = "The quoted evidence is not in the project."
                self.dropped.append(Dropped(title=finding.title, reason=reason))
            elif chosen is not None and not any(item.path in chosen for item in checked.evidence):
                reason = "It is not about the chosen files."
                self.left_out.append(Dropped(title=finding.title, reason=reason))
            else:
                kept.append(checked)
        return kept

    async def _challenge(self, findings: list[DraftFinding], limit_usd: float) -> list[Finding]:
        try:
            notes = await self.context.ask(
                ModelTask(
                    name="challenge",
                    instructions=prompts.challenge_instructions(),
                    prompt=prompts.with_findings(self.facts, findings),
                    output_type=SkepticNotes,
                    workspace=self.source.folder,
                    model=self.judge_model,
                ),
                limit_usd,
            )
            verdicts = {verdict.finding: verdict for verdict in notes.verdicts}
        except TaskFailed as error:
            self.not_examined.append(f"{count_findings(len(findings))} not challenged: {error}.")
            verdicts = {}

        kept = []
        for number, draft in enumerate(findings, start=1):
            verdict = verdicts.get(number)
            if verdict is not None and verdict.ruling is Ruling.REFUTED:
                self.dropped.append(Dropped(title=draft.title, reason=verdict.reason))
                continue
            finding = Finding(**draft.model_dump(), challenged=verdict is not None)
            if verdict is not None and verdict.ruling is Ruling.OVERSTATED:
                # The skeptic may only make a finding less urgent.
                finding.level = max(finding.level, verdict.level, key=lambda level: level.rank)
            # It may also only make a finding less certain, and what nobody tested is not certain.
            tested = Confidence.MEDIUM if verdict is None else verdict.confidence
            finding.confidence = max(finding.confidence, tested, key=lambda sure: sure.rank)
            kept.append(finding)
        return kept

    async def _combine(self, objective: str, findings: list[Finding]) -> list[Finding]:
        if len(findings) < 2:
            return findings
        self._progress("Combining findings about the same problem")
        try:
            overlaps = await self.context.ask(
                ModelTask(
                    name="combine",
                    instructions=prompts.combine_instructions(),
                    prompt=prompts.to_combine(objective, findings),
                    output_type=Overlaps,
                    workspace=self.source.folder,
                ),
                self.context.budget.remaining_usd,
            )
        except TaskFailed as error:
            gap = "Findings may repeat each other, and were not compared to find the most urgent"
            self.not_examined.append(f"{gap}: {error}.")
            return findings
        self.case_against = overlaps.case_against.strip()
        for place, number in reversed(list(enumerate(overlaps.order, start=1))):
            if 1 <= number <= len(findings):
                findings[number - 1].place = place
        return join(findings, overlaps)

    def _strict_enough(self, findings: list[Finding]) -> list[Finding]:
        if self.request.strictness is Strictness.RUTHLESS:
            return findings
        lenient = self.request.strictness is Strictness.LENIENT
        kept = []
        for finding in findings:
            if finding.confidence is Confidence.LOW:
                reason = "Low confidence."
            elif lenient and finding.level is Level.OPTIONAL:
                reason = "Below the level that a lenient critique reports."
            else:
                kept.append(finding)
                continue
            self.dropped.append(Dropped(title=finding.title, reason=reason))
        return kept

    def _within_filters(self, ranked: list[Finding]) -> list[Finding]:
        lowest, top = self.request.min_level, self.request.top
        kept = []
        for finding in ranked:
            if lowest is not None and finding.level.rank > lowest.rank:
                reason = f"Its level is '{finding.level.title}'."
            elif top is not None and len(kept) == top:
                reason = f"It is not among the {top} most urgent."
            else:
                kept.append(finding)
                continue
            self.left_out.append(Dropped(title=finding.title, reason=reason))
        return kept


@dataclass(frozen=True)
class Part:
    files: list[str]
    code: str


def parts_of(files: list[str], source: Source) -> list[Part]:
    """The files with line numbers, in parts that are short enough to read with care."""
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
        lines = text.splitlines()
        if len(lines) > room:
            close()
        for start in range(0, len(lines), PART_LINES):
            piece = lines[start : start + PART_LINES]
            if len(piece) > room:
                close()
            numbered = "\n".join(f"{n}\t{line}" for n, line in enumerate(piece, start + 1))
            names.append(path)
            blocks.append(f"=== {path}, from line {start + 1} ===\n{numbered}")
            room -= len(piece)
    close()
    return parts


def rank(findings: list[Finding]) -> list[Finding]:
    """By level, then by the comparison of all findings. The rest only settles what that left."""
    categories = list(Category)
    return sorted(
        findings,
        key=lambda f: (
            f.level.rank,
            f.place or len(findings) + 1,
            f.confidence.rank,
            categories.index(f.category),
            f.title,
        ),
    )


def _covered(categories: list[Category]) -> str:
    return " and ".join(category.title for category in categories)


def join(findings: list[Finding], overlaps: Overlaps) -> list[Finding]:
    """Turn each group into one finding, carrying the evidence of the others.

    That is the one already on record, if there is one, so that it keeps its number."""
    joined: list[Finding] = []
    used: set[int] = set()
    for group in overlaps.groups:
        numbers = {n for n in group.findings if 1 <= n <= len(findings)} - used
        if len(numbers) < 2:
            continue
        members = rank([findings[n - 1] for n in numbers])
        known = [finding for finding in members if finding.number]
        if len(known) > 1:
            continue  # Two numbers on record stay two findings.
        first = known[0] if known else members[0]
        others = [finding for finding in members if finding is not first]
        lead = first.model_copy(deep=True)
        lead.place = min((m.place for m in members if m.place), default=0)
        if members[0].level is not first.level:
            lead.level, lead.was = members[0].level, first.was or first.level
        for other in others:
            for item in other.evidence:
                if not any(_same_lines(item, shown) for shown in lead.evidence):
                    lead.evidence.append(item)
            lead.includes.append(other.title)
            if other.category not in (lead.category, *lead.also_raised_as):
                lead.also_raised_as.append(other.category)
        del lead.evidence[MAX_EVIDENCE:]
        used |= numbers
        joined.append(lead)
    alone = [finding for n, finding in enumerate(findings, start=1) if n not in used]
    return joined + alone


def _same_lines(one: Evidence, other: Evidence) -> bool:
    if one.path != other.path or one.kind is not other.kind:
        return False
    if one.kind is EvidenceKind.OBSERVATION:
        return one.text == other.text
    one_end = one.line + len(one.text.strip().splitlines())
    other_end = other.line + len(other.text.strip().splitlines())
    return one.line < other_end and other.line < one_end
