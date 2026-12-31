"""Runs Critica's steps: map, understand, criticize, challenge, combine, rank."""

from __future__ import annotations

import asyncio
from importlib.metadata import version
from itertools import combinations
from pathlib import Path

from ...core import ModelTask, RunContext, TaskFailed
from . import prompts
from .evidence import check_evidence
from .models import (
    Category,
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
    Use,
    Uses,
)
from .reading import Reader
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

UNDERSTAND_SHARE = 0.12
USES_SHARE = 0.06
CRITICIZE_SHARE = 0.25
CLOSE_SHARE = 0.37
CHALLENGE_SHARE = 0.15
COMBINE_SHARE = 0.05
"""Shares of the budget. Unspent money goes to reading more code, then to challenging."""

QUICK_SHARE = 0.5
"""The share of the unspent money for a short second try. Challenging needs the rest."""

MAX_BATCH = 8
"""The most findings that one skeptic tests."""

MAX_EVIDENCE = 4
"""The most quotes that a combined finding keeps."""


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
        self.reader = Reader(context, source, request, self.budget_usd)

    async def run(self) -> Critique:
        self.context.progress(f"Mapped {len(self.source.map.files)} files.")
        understanding, uses = await asyncio.gather(self._understand(), self._list_uses())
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
        self.reader.prepare(brief, understanding.core_files if understanding else [], uses)
        still_open, _, *notes = await asyncio.gather(
            self._recheck(earlier, limit),
            self.reader.read(self.budget_usd * CLOSE_SHARE),
            *(self._criticize(name, wanted, brief, limit) for name, wanted in specialists),
        )
        notes += await self._look_quickly(brief)
        kept = self.budget_usd * (CHALLENGE_SHARE + COMBINE_SHARE)
        await self.reader.read(self.context.budget.remaining_usd - kept)
        self.not_examined += self.reader.gaps()
        if not self.reader.finished and all(note is None for note in notes):
            why = (
                "; ".join(sorted(self.failures | self.reader.failures))
                or "the spending limit was reached"
            )
            raise TaskFailed(f"no critic could finish: {why}")

        drafts = [self._with_real_evidence(note.findings) if note else [] for note in notes]
        close = self._with_real_evidence(self.reader.findings)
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
            followed=self.reader.followed,
            model=self._models(),
            budget_usd=self.budget_usd,
            critica_version=version("critica"),
            cost_usd=round(self._spent(), 4),
        )

    def _covers(self, issue: Issue) -> bool:
        """Whether the filters include an earlier finding. The others stay unchanged."""
        chosen = self.source.map.chosen
        return issue.finding.category in self.request.categories and (
            chosen is None or any(item.path in chosen for item in issue.finding.evidence)
        )

    async def _recheck(self, earlier: list[Issue], limit_usd: float) -> list[Finding]:
        """Check each earlier finding, and return the ones still open."""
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
        """Number the findings and update the record."""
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
        """The filters in use, for the report."""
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
        """Each specialist's name and its categories in this run."""
        focus = self.request.categories
        chosen = [
            (specialist.name, [category for category in specialist.categories if category in focus])
            for specialist in prompts.SPECIALISTS
        ]
        return [(name, wanted) for name, wanted in chosen if wanted]

    async def _list_uses(self) -> list[Use]:
        """List what the project lets people do, for reading the code use by use."""
        if not self.reader.has_work:
            return []
        try:
            listed = await self.context.ask(
                ModelTask(
                    name="list uses",
                    instructions=prompts.list_uses_instructions(),
                    prompt=self.facts,
                    output_type=Uses,
                    workspace=self.source.folder,
                ),
                self.budget_usd * USES_SHARE,
            )
        except TaskFailed as error:
            self.not_examined.append(f"The code was not checked use by use: {error}.")
            return []
        return listed.uses

    async def _look_quickly(self, brief: str) -> list[CriticNotes | None]:
        """Give critics that ran out of money a short second try."""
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
            # It may only lower confidence. An untested finding is never highly certain.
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
                    prompt=prompts.to_combine(objective, findings, quoting_the_same(findings)),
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


def rank(findings: list[Finding]) -> list[Finding]:
    """Sort by level, then by the comparison of all findings, then by the tie-breakers below."""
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

    A finding already on record is the one kept, so its number stays."""
    joined: list[Finding] = []
    used: set[int] = set()
    same = [pair for pair in overlaps.pairs if pair.same_problem]
    # A finding joins once, so that a chain of pairs cannot pull different problems together.
    for group in [*overlaps.groups, *same]:
        numbers = {n for n in group.findings if 1 <= n <= len(findings)} - used
        if len(numbers) < 2:
            continue
        members = rank([findings[n - 1] for n in numbers])
        known = [finding for finding in members if finding.number]
        if len(known) > 1:
            continue  # Never join two findings that are both on record.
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


def quoting_the_same(findings: list[Finding]) -> list[tuple[int, int]]:
    """Pairs of findings that share quoted lines, by number. Those often repeat each other."""
    return [
        (one, other)
        for (one, first), (other, second) in combinations(enumerate(findings, start=1), 2)
        if not (first.number and second.number)
        and any(_same_lines(a, b) for a in first.evidence for b in second.evidence)
    ]


def _same_lines(one: Evidence, other: Evidence) -> bool:
    if one.path != other.path or one.kind is not other.kind:
        return False
    if one.kind is EvidenceKind.OBSERVATION:
        return one.text == other.text
    one_end = one.line + len(one.text.strip().splitlines())
    other_end = other.line + len(other.text.strip().splitlines())
    return one.line < other_end and other.line < one_end
