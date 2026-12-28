"""Critica's steps: map, understand, criticize, challenge, combine, rank."""

from __future__ import annotations

import asyncio
from importlib.metadata import version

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
    Ruling,
    SkepticNotes,
    Strictness,
    Understanding,
)
from .report import count_findings
from .source import Source, open_source

UNDERSTAND_SHARE = 0.15
CRITICIZE_SHARE = 0.55
COMBINE_SHARE = 0.05
"""Shares of the budget. Challenging gets the rest, plus whatever the earlier steps left over."""

MAX_EVIDENCE = 4
"""How much evidence a finding keeps after others were joined to it."""


class Critica:
    name = "critica"
    description = "Criticizes a software project or design and ranks what to improve first."

    async def run(self, request: CritiqueRequest, context: RunContext) -> Critique:
        opening = open_source(request.target, request.paths, request.since)
        # Cloning and copying can be slow, and other work may share this event loop.
        source = await asyncio.to_thread(opening.__enter__)
        try:
            return await _Critique(request, context, source).run()
        finally:
            opening.__exit__(None, None, None)


class _Critique:
    def __init__(self, request: CritiqueRequest, context: RunContext, source: Source) -> None:
        self.request = request
        self.context = context
        self.source = source
        self.budget_usd = context.budget.remaining_usd
        self.spent_before = context.budget.spent_usd
        self.facts = prompts.brief(request, source.map)
        self.dropped: list[Dropped] = []
        self.left_out: list[Dropped] = []
        self.not_examined: list[str] = []

    async def run(self) -> Critique:
        self.context.progress(f"Mapped {len(self.source.map.files)} files.")
        understanding = await self._understand()
        brief = prompts.with_understanding(self.facts, understanding)

        specialists = self._specialists()
        self._progress("Criticizing: " + ", ".join(name for name, _ in specialists))
        limit = self.budget_usd * CRITICIZE_SHARE / len(specialists)
        notes = await asyncio.gather(
            *(self._criticize(name, wanted, brief, limit) for name, wanted in specialists)
        )
        if all(note is None for note in notes):
            raise TaskFailed("no critic could finish. " + " ".join(self.not_examined))

        drafts = [self._with_real_evidence(note.findings) if note else [] for note in notes]
        batches = [batch for batch in drafts if batch]
        self._progress(f"Challenging {count_findings(sum(map(len, batches)))}")
        for_challenges = self.context.budget.remaining_usd - self.budget_usd * COMBINE_SHARE
        limit = for_challenges / max(1, len(batches))
        challenged = await asyncio.gather(*(self._challenge(batch, limit) for batch in batches))

        findings = [finding for batch in challenged for finding in batch]
        findings = await self._combine(self._strict_enough(findings))
        findings = self._within_filters(rank(findings))
        return Critique(
            target=self.request.target,
            understanding=understanding,
            objective_was_inferred=not self.request.objective,
            findings=findings,
            left_out=self.left_out,
            dropped=self.dropped,
            not_examined=self.not_examined,
            scope=self._scope(),
            model=self.context.runtime.model,
            budget_usd=self.budget_usd,
            critica_version=version("agents-basket"),
            cost_usd=round(self._spent(), 4),
        )

    def _spent(self) -> float:
        return self.context.budget.spent_usd - self.spent_before

    def _progress(self, message: str) -> None:
        self.context.progress(f"{message} (${self._spent():.2f} spent so far).")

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

    async def _understand(self) -> Understanding:
        self.context.progress("Reading the project.")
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

    def _specialists(self) -> list[tuple[str, list[Category]]]:
        """Each critic's name and the categories it should cover in this run."""
        focus = self.request.categories
        chosen = [
            (specialist.name, [category for category in specialist.categories if category in focus])
            for specialist in prompts.SPECIALISTS
        ]
        return [(name, wanted) for name, wanted in chosen if wanted]

    async def _criticize(
        self, name: str, wanted: list[Category], brief: str, limit_usd: float
    ) -> CriticNotes | None:
        try:
            notes = await self.context.ask(
                ModelTask(
                    name=f"criticize {name}",
                    instructions=prompts.criticize_instructions(
                        wanted, self.request.strictness, self.request.min_level
                    ),
                    prompt=brief,
                    output_type=CriticNotes,
                    workspace=self.source.folder,
                ),
                limit_usd,
            )
        except TaskFailed as error:
            covered = " and ".join(category.title for category in wanted)
            self.not_examined.append(f"{covered}: {error}.")
            return None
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
            kept.append(finding)
        return kept

    async def _combine(self, findings: list[Finding]) -> list[Finding]:
        if len(findings) < 2:
            return findings
        self._progress("Combining findings about the same problem")
        try:
            overlaps = await self.context.ask(
                ModelTask(
                    name="combine",
                    instructions=prompts.combine_instructions(),
                    prompt=prompts.to_combine(findings),
                    output_type=Overlaps,
                    workspace=self.source.folder,
                ),
                self.context.budget.remaining_usd,
            )
        except TaskFailed as error:
            self.not_examined.append(f"Findings may repeat each other: {error}.")
            return findings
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
    categories = list(Category)
    return sorted(
        findings,
        key=lambda f: (f.level.rank, f.confidence.rank, categories.index(f.category), f.title),
    )


def join(findings: list[Finding], overlaps: Overlaps) -> list[Finding]:
    """Turn each group into its most urgent finding, carrying the evidence of the others."""
    joined: list[Finding] = []
    used: set[int] = set()
    for group in overlaps.groups:
        numbers = {n for n in group.findings if 1 <= n <= len(findings)} - used
        if len(numbers) < 2:
            continue
        used |= numbers
        first, *others = rank([findings[n - 1] for n in numbers])
        lead = first.model_copy(deep=True)
        for other in others:
            for item in other.evidence:
                if not any(_same_lines(item, shown) for shown in lead.evidence):
                    lead.evidence.append(item)
            lead.includes.append(other.title)
            if other.category not in (lead.category, *lead.also_raised_as):
                lead.also_raised_as.append(other.category)
        del lead.evidence[MAX_EVIDENCE:]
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
