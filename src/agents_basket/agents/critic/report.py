"""Writes a critique as Markdown for people."""

from __future__ import annotations

import re

from .models import Critique, Evidence, EvidenceKind, Finding, Level

LEVEL_MEANING = {
    Level.FIX_NOW: "Breaks the objective, loses data, or exposes users.",
    Level.FIX_SOON: "Will cause failures or block growth.",
    Level.IMPROVE: "Costs time or clarity, but is not dangerous.",
    Level.CONSIDER: "A better option worth weighing.",
}


def to_markdown(critique: Critique) -> str:
    reading = critique.understanding
    inferred = " (inferred, because none was given)" if critique.objective_was_inferred else ""
    lines = [
        "# Critique",
        "",
        f"Target: `{critique.target}`",
        "",
        _headline(critique),
        "",
        f"**Objective{inferred}:** {reading.objective}",
        "",
        f"**What it is:** {reading.summary}",
        "",
    ]
    if critique.not_examined:
        lines += ["## Gaps in this critique", "", *_bullets(critique.not_examined), ""]

    number = 0
    for level in Level:
        findings = [finding for finding in critique.findings if finding.level is level]
        if not findings:
            continue
        lines += [f"## {level.rank}. {level.title}", "", LEVEL_MEANING[level], ""]
        for finding in findings:
            number += 1
            lines += _finding(number, finding)

    if critique.questions:
        lines += ["## Hard questions", "", *_bullets(critique.questions), ""]
    if reading.keep:
        lines += ["## Keep as it is", "", *_bullets(reading.keep), ""]
    if reading.assumptions:
        lines += ["## Assumptions it rests on", "", *_bullets(reading.assumptions), ""]
    if critique.dropped:
        rejected = [f"{item.title} {item.reason}" for item in critique.dropped]
        lines += ["## Raised and rejected", "", *_bullets(rejected), ""]
    lines += [f"Cost of this critique: about ${critique.cost_usd:.2f}.", ""]
    return "\n".join(lines)


def _headline(critique: Critique) -> str:
    if not critique.findings:
        return "No problems survived checking."
    counts = []
    for level in Level:
        count = sum(finding.level is level for finding in critique.findings)
        if count:
            counts.append(f"{count} {level.title.lower()}")
    return f"**{count_findings(len(critique.findings))}:** {', '.join(counts)}."


def count_findings(number: int) -> str:
    return f"{number} finding" if number == 1 else f"{number} findings"


def _finding(number: int, finding: Finding) -> list[str]:
    categories = [finding.category.title, *(c.title for c in finding.also_raised_as)]
    label = f"{', '.join(categories)} · {finding.confidence.value} confidence"
    if not finding.challenged:
        label += " · not challenged"
    lines = [f"### {number}. {finding.title}", "", f"*{label}*", ""]
    for item in finding.evidence:
        lines += _evidence(item)
    if finding.includes:
        lines += ["Also covers:", "", *_bullets(finding.includes), ""]
    return lines + [
        f"**Why it matters:** {finding.why_it_matters}",
        "",
        f"**What to do:** {finding.what_to_do}",
        "",
    ]


def _evidence(item: Evidence) -> list[str]:
    if item.kind is EvidenceKind.OBSERVATION:
        place = f"`{item.path}`: " if item.path else ""
        return [f"{place}{item.text}", ""]
    # The quote comes from the project, so its own backticks must not end the block early.
    longest = max((len(run) for run in re.findall(r"`+", item.text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"`{item.path}:{item.line}`", "", fence, item.text.strip("\n"), fence, ""]


def _bullets(items: list[str]) -> list[str]:
    return [f"- {item}" for item in items]
