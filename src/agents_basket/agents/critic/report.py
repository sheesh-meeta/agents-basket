"""Writes a critique for people: Markdown, and a short table for the terminal."""

from __future__ import annotations

import re

from .models import Critique, Effort, Evidence, EvidenceKind, Finding, Level

LEVEL_MEANING = {
    Level.FIX_NOW: "Breaks the objective, loses data, or exposes users.",
    Level.FIX_SOON: "Will cause failures or block growth.",
    Level.IMPROVE: "Costs time or clarity, but is not dangerous.",
    Level.CONSIDER: "A better option worth weighing.",
}


def to_markdown(critique: Critique) -> str:
    reading = critique.understanding
    inferred = " (inferred, because none was given)" if critique.objective_was_inferred else ""
    lines = ["# Critique", "", f"Target: `{critique.target}`", "", _headline(critique), ""]
    if critique.scope:
        lines += ["**This is a partial critique.** It used these filters:", ""]
        lines += [*_bullets(critique.scope), ""]
    if critique.findings:
        lines += [
            "| # | Level | Problem | Where | Category | Effort |",
            "| --- | --- | --- | --- | --- | --- |",
            *(_row(number, finding) for number, finding in enumerate(critique.findings, start=1)),
            "",
        ]
    if quick := quick_wins(critique):
        links = ", ".join(f"[{number}](#finding-{number})" for number in quick)
        lines += [f"**Quick wins** (urgent and small): {links}", ""]
    lines += [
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
    for heading, items in (
        ("Left out by your filters", critique.left_out),
        ("Raised and rejected", critique.dropped),
    ):
        if items:
            listed = _bullets([f"{item.title} {item.reason}" for item in items])
            lines += _folded(f"{heading} ({len(items)})", [*listed, ""])
    return "\n".join([*lines, run_note(critique), ""])


def to_table(critique: Critique, width: int) -> str:
    """The findings as one line each, for the terminal."""
    rows = [
        (str(number), finding.level.title, finding.effort.value, " ".join(finding.title.split()))
        for number, finding in enumerate(critique.findings, start=1)
    ]
    rows.insert(0, ("#", "Level", "Effort", "Problem"))
    sizes = [max(len(row[column]) for row in rows) for column in range(3)]
    space = max(20, width - sum(sizes) - 6)
    lines = []
    for *cells, title in rows:
        short = title if len(title) <= space else title[: space - 3].rstrip() + "..."
        start = "  ".join(cell.ljust(size) for cell, size in zip(cells, sizes, strict=True))
        lines.append(f"{start}  {short}")
    return "\n".join(lines)


def quick_wins(critique: Critique) -> list[int]:
    """The numbers of the findings that are urgent but take little work."""
    urgent = (Level.FIX_NOW, Level.FIX_SOON)
    return [
        number
        for number, finding in enumerate(critique.findings, start=1)
        if finding.level in urgent and finding.effort is Effort.SMALL
    ]


def run_note(critique: Critique) -> str:
    return (
        f"Made by critic {critique.critic_version} with {critique.model}. "
        f"Cost: about ${critique.cost_usd:.2f} of a ${critique.budget_usd:.2f} limit."
    )


def place(finding: Finding) -> str:
    """Where to look first. Empty if the finding is not about one file."""
    for item in finding.evidence:
        if item.path:
            return f"{item.path}:{item.line}" if item.line else item.path
    return ""


def _row(number: int, finding: Finding) -> str:
    where = place(finding)
    cells = [
        f"[{number}](#finding-{number})",
        finding.level.title,
        finding.title,
        f"`{where}`" if where else "",
        finding.category.title,
        finding.effort.value,
    ]
    return "| " + " | ".join(" ".join(cell.split()).replace("|", "\\|") for cell in cells) + " |"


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
    label = f"{', '.join(categories)} · {finding.effort.value} effort"
    label += f" · {finding.confidence.value} confidence"
    if not finding.challenged:
        label += " · not challenged"
    lines = [
        f'<a id="finding-{number}"></a>',
        "",
        f"### {number}. {finding.title}",
        "",
        f"*{label}*",
        "",
        f"**Why it matters:** {finding.why_it_matters}",
        "",
        f"**What to do:** {finding.what_to_do}",
        "",
        *_evidence(finding.evidence[0]),
    ]
    more = [line for item in finding.evidence[1:] for line in _evidence(item)]
    if finding.includes:
        more += ["Also covers:", "", *_bullets(finding.includes), ""]
    return lines + (_folded("More evidence", more) if more else [])


def _folded(summary: str, lines: list[str]) -> list[str]:
    return ["<details>", f"<summary>{summary}</summary>", "", *lines, "</details>", ""]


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
