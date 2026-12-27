"""The critic's steps: map, understand, criticize, challenge, rank."""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher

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
    Finding,
    Level,
    Ruling,
    SkepticNotes,
    Strictness,
    Understanding,
)
from .report import count_findings
from .source import Source, open_source

UNDERSTAND_SHARE = 0.15
CRITICIZE_SHARE = 0.55
"""Shares of the budget. Challenging gets the rest, plus whatever the earlier steps left over."""

NEARBY_LINES = 3
SIMILAR_TITLES = 0.6


class Critic:
    name = "critic"
    description = "Criticizes a software project or design and ranks what to improve first."

    async def run(self, request: CritiqueRequest, context: RunContext) -> Critique:
        with open_source(request.target) as source:
            return await _Critique(request, context, source).run()


class _Critique:
    def __init__(self, request: CritiqueRequest, context: RunContext, source: Source) -> None:
        self.request = request
        self.context = context
        self.source = source
        self.budget_usd = context.budget.remaining_usd
        self.spent_before = context.budget.spent_usd
        self.facts = prompts.brief(request, source.map)
        self.dropped: list[Dropped] = []
        self.not_examined: list[str] = []

    async def run(self) -> Critique:
        self.context.progress(f"Mapped {len(self.source.map.files)} files.")
        understanding = await self._understand()
        brief = prompts.with_understanding(self.facts, understanding)

        specialists = self._specialists()
        self.context.progress("Criticizing: " + ", ".join(name for name, _ in specialists) + ".")
        limit = self.budget_usd * CRITICIZE_SHARE / len(specialists)
        notes = await asyncio.gather(
            *(self._criticize(name, wanted, brief, limit) for name, wanted in specialists)
        )
        if all(note is None for note in notes):
            raise TaskFailed("no critic could finish. " + " ".join(self.not_examined))

        drafts = [self._with_real_evidence(note.findings) if note else [] for note in notes]
        batches = [batch for batch in drafts if batch]
        self.context.progress(f"Challenging {count_findings(sum(map(len, batches)))}.")
        limit = self.context.budget.remaining_usd / max(1, len(batches))
        challenged = await asyncio.gather(*(self._challenge(batch, limit) for batch in batches))

        findings = [finding for batch in challenged for finding in batch]
        return Critique(
            target=self.request.target,
            understanding=understanding,
            objective_was_inferred=not self.request.objective,
            findings=rank(merge(self._strict_enough(findings))),
            questions=[question for note in notes if note for question in note.questions],
            dropped=self.dropped,
            not_examined=self.not_examined,
            cost_usd=round(self.context.budget.spent_usd - self.spent_before, 4),
        )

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
        focus = self.request.focus or list(Category)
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
                    instructions=prompts.criticize_instructions(wanted, self.request.strictness),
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
        for finding in findings:
            checked = check_evidence(finding, self.source)
            if checked is None:
                reason = "The quoted evidence is not in the project."
                self.dropped.append(Dropped(title=finding.title, reason=reason))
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

    def _strict_enough(self, findings: list[Finding]) -> list[Finding]:
        if self.request.strictness is Strictness.RUTHLESS:
            return findings
        lenient = self.request.strictness is Strictness.LENIENT
        kept = []
        for finding in findings:
            if finding.confidence is Confidence.LOW:
                reason = "Low confidence."
            elif lenient and finding.level is Level.CONSIDER:
                reason = "Below the level that a lenient critique reports."
            else:
                kept.append(finding)
                continue
            self.dropped.append(Dropped(title=finding.title, reason=reason))
        return kept


def rank(findings: list[Finding]) -> list[Finding]:
    categories = list(Category)
    return sorted(
        findings,
        key=lambda f: (f.level.rank, f.confidence.rank, categories.index(f.category), f.title),
    )


def merge(findings: list[Finding]) -> list[Finding]:
    """Join findings that different critics raised about the same place in similar words."""
    merged: list[Finding] = []
    for finding in rank(findings):
        twin = next((other for other in merged if _same_problem(finding, other)), None)
        if twin is None:
            merged.append(finding.model_copy(deep=True))
        elif finding.category not in (twin.category, *twin.also_raised_as):
            twin.also_raised_as.append(finding.category)
    return merged


def _same_problem(one: Finding, other: Finding) -> bool:
    same_place = any(
        a.path and a.path == b.path and abs(a.line - b.line) <= NEARBY_LINES
        for a in one.evidence
        for b in other.evidence
    )
    if not same_place:
        return False
    likeness = SequenceMatcher(None, one.title.lower(), other.title.lower()).ratio()
    return likeness >= SIMILAR_TITLES
