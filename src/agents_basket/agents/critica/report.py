"""Writes a critique for people: Markdown, and a short table for the terminal."""

from __future__ import annotations

import re

from .models import Confidence, Critique, Evidence, EvidenceKind, Finding, Level

LEVEL_MEANING = {
    Level.FIX_NOW: "Breaks the goal, loses data or exposes users.",
    Level.FIX_SOON: "Will cause failures or block growth.",
    Level.FIX_LATER: "Costs time or clarity, but is not dangerous.",
    Level.OPTIONAL: "A better way worth weighing. Fine to leave as it is.",
}
LEVEL_MARK = {
    Level.FIX_NOW: "🔴",
    Level.FIX_SOON: "🟠",
    Level.FIX_LATER: "🔵",
    Level.OPTIONAL: "⚪",
}


def to_markdown(critique: Critique) -> str:
    inferred = " (inferred)" if critique.objective_was_inferred else ""
    lines = [
        "# Critique",
        "",
        f"Target: `{critique.target}`",
        "",
        f"**Objective{inferred}:** {critique.understanding.objective}",
        "",
        f"**{headline(critique)}**",
        "",
    ]
    if critique.scope:
        lines += ["This is a partial critique. It used these filters:", ""]
        lines += [*_bullets(critique.scope), ""]
    if critique.not_examined:
        lines += ["Gaps in this critique:", "", *_bullets(critique.not_examined), ""]
    if critique.findings:
        lines += [
            "| # | Urgency | Problem | Where | Effort |",
            "| --- | --- | --- | --- | --- |",
            *(_row(number, finding) for number, finding in enumerate(critique.findings, start=1)),
            "",
        ]
    for level, findings in by_level(critique):
        lines += [f"## {LEVEL_MARK[level]} {level.title}", "", LEVEL_MEANING[level], ""]
        for number, finding in findings:
            lines += _finding(number, finding)
    return "\n".join([*lines, *closing_notes(critique), ""])


def by_level(critique: Critique) -> list[tuple[Level, list[tuple[int, Finding]]]]:
    """The numbered findings of each level that has any, most urgent first."""
    numbered = list(enumerate(critique.findings, start=1))
    groups = [(level, [pair for pair in numbered if pair[1].level is level]) for level in Level]
    return [(level, findings) for level, findings in groups if findings]


def to_table(critique: Critique, width: int) -> str:
    """The findings as one line each, for the terminal."""
    rows = [
        (str(number), finding.level.title, finding.effort.value, " ".join(finding.title.split()))
        for number, finding in enumerate(critique.findings, start=1)
    ]
    rows.insert(0, ("#", "Urgency", "Effort", "Problem"))
    sizes = [max(len(row[column]) for row in rows) for column in range(3)]
    space = max(20, width - sum(sizes) - 6)
    lines = []
    for *cells, title in rows:
        short = title if len(title) <= space else title[: space - 3].rstrip() + "..."
        start = "  ".join(cell.ljust(size) for cell, size in zip(cells, sizes, strict=True))
        lines.append(f"{start}  {short}")
    return "\n".join(lines)


def headline(critique: Critique) -> str:
    counts = [f"{len(found)} {level.title.lower()}" for level, found in by_level(critique)]
    if not counts:
        return "No problems survived checking."
    return f"{count_findings(len(critique.findings))}: {', '.join(counts)}."


def closing_notes(critique: Critique) -> list[str]:
    notes = [
        f"Made by Critica {critique.critica_version} with {critique.model}. "
        f"Cost: about ${critique.cost_usd:.2f} of a ${critique.budget_usd:.2f} limit."
    ]
    hidden = []
    if critique.left_out:
        hidden.append(f"{len(critique.left_out)} left out by your filters")
    if critique.dropped:
        hidden.append(f"{len(critique.dropped)} rejected after checking")
    if hidden:
        notes.append(f"Not shown: {' and '.join(hidden)}. They are listed in critique.json.")
    return ["  \n".join(notes)]


def place(finding: Finding) -> str:
    """Where to look first. Empty if the finding is not about one file."""
    for item in finding.evidence:
        if item.path:
            return f"{item.path}:{item.line}" if item.line else item.path
    return ""


def labels(finding: Finding) -> list[str]:
    """What to know about a finding besides its urgency. Doubts are named, certainty is not."""
    named = [finding.category.title, f"{finding.effort.value} effort"]
    if finding.confidence is not Confidence.HIGH:
        named.append(f"{finding.confidence.value} confidence")
    if not finding.challenged:
        named.append("not double-checked")
    return named


def _row(number: int, finding: Finding) -> str:
    where = place(finding)
    cells = [
        f"[{number}](#finding-{number})",
        f"{LEVEL_MARK[finding.level]} {finding.level.title}",
        finding.title,
        f"`{where}`" if where else "",
        finding.effort.value.capitalize(),
    ]
    return "| " + " | ".join(" ".join(cell.split()).replace("|", "\\|") for cell in cells) + " |"


def count_findings(number: int) -> str:
    return f"{number} finding" if number == 1 else f"{number} findings"


def _finding(number: int, finding: Finding) -> list[str]:
    details = [finding.explanation, ""]
    details += [line for item in finding.evidence for line in _evidence(item)]
    if finding.includes:
        details += ["Also covers:", "", *_bullets(finding.includes), ""]
    return [
        f'<a id="finding-{number}"></a>',
        "",
        f"### {number}. {finding.title}",
        "",
        f"*{' · '.join(labels(finding))}*",
        "",
        finding.impact,
        "",
        f"**Fix:** {finding.what_to_do}",
        "",
        *_folded("Details and evidence", details),
    ]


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
