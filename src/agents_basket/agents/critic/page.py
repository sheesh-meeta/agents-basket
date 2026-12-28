"""Writes a critique as one HTML page that can be filtered and needs no internet connection."""

from __future__ import annotations

import re
from base64 import b64encode
from collections.abc import Iterable
from hashlib import sha256
from html import escape
from importlib.resources import files

from .models import Category, Critique, Effort, Evidence, EvidenceKind, Finding, Level
from .report import place, quick_wins, run_note


def to_html(critique: Critique) -> str:
    """Everything in a critique can come from the criticized project, so all of it is escaped."""
    style = _asset("page.css")
    script = _asset("page.js")
    # Only this exact script may run, so markup that slipped through could still do nothing.
    policy = (
        f"default-src 'none'; style-src 'sha256-{_hash(style)}'; "
        f"script-src 'sha256-{_hash(script)}'; base-uri 'none'; form-action 'none'"
    )
    reading = critique.understanding
    inferred = " (inferred)" if critique.objective_was_inferred else ""
    quick = quick_wins(critique)
    body = [
        "<header>",
        "<h1>Critique</h1>",
        f'<p class="target">{escape(critique.target)}</p>',
        f"<p><strong>Objective{inferred}:</strong> {_prose(reading.objective)}</p>",
        "</header>",
    ]
    if critique.scope:
        body += ['<section class="notice"><strong>This is a partial critique.</strong>']
        body += [_list(critique.scope), "</section>"]
    if critique.not_examined:
        body += ['<section class="notice"><strong>Gaps in this critique</strong>']
        body += [_list(critique.not_examined), "</section>"]
    if critique.findings:
        body += [_filters(critique.findings), '<p id="count" role="status"></p>']
        body += [
            _finding(number, finding, number in quick)
            for number, finding in enumerate(critique.findings, start=1)
        ]
    else:
        body.append("<p>No problems survived checking.</p>")
    dropped = [f"{item.title} {item.reason}" for item in critique.dropped]
    left_out = [f"{item.title} {item.reason}" for item in critique.left_out]
    for heading, items, is_open in (
        ("Hard questions", critique.questions, True),
        ("Keep as it is", reading.keep, True),
        ("What it is", [reading.summary, reading.design], False),
        ("Assumptions it rests on", reading.assumptions, False),
        ("Left out by your filters", left_out, False),
        ("Raised and rejected", dropped, False),
    ):
        if items:
            opened = " open" if is_open else ""
            body.append(f'<details class="extra"{opened}><summary>{heading}</summary>')
            body += [_list(items), "</details>"]
    body.append(f"<footer>{escape(run_note(critique))}</footer>")
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            f'<meta http-equiv="Content-Security-Policy" content="{policy}">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Critique</title>",
            f"<style>{style}</style>",
            "</head>",
            "<body>",
            "<main>",
            *body,
            "</main>",
            f"<script>{script}</script>",
            "</body>",
            "</html>",
            "",
        ]
    )


def _asset(name: str) -> str:
    return files(__package__).joinpath(name).read_text(encoding="utf-8")


def _hash(text: str) -> str:
    return b64encode(sha256(text.encode()).digest()).decode()


def _prose(text: str) -> str:
    """Escaped text, with `code` between backticks shown as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))


def _list(items: Iterable[str]) -> str:
    return "<ul>" + "".join(f"<li>{_prose(item)}</li>" for item in items) + "</ul>"


def _filters(findings: list[Finding]) -> str:
    levels = [(level.value, level.title) for level in Level]
    categories = [(category.value, category.title) for category in Category]
    efforts = [(effort.value, f"{effort.value.capitalize()} effort") for effort in Effort]
    return "\n".join(
        [
            '<form id="filters" hidden>',
            _choices("Level", "level", levels, [f.level for f in findings]),
            _select("Category", "category", categories, [f.category for f in findings]),
            _select("Effort", "effort", efforts, [f.effort for f in findings]),
            '<label>Search <input type="search" name="text"></label>',
            '<button type="button" id="toggle">Open all</button>',
            "</form>",
        ]
    )


def _choices(label: str, name: str, options: list[tuple[str, str]], present: list[str]) -> str:
    boxes = "".join(
        f'<label class="chip {value}"><input type="checkbox" name="{name}" value="{value}" checked>'
        f" {title} <span>{present.count(value)}</span></label>"
        for value, title in options
        if value in present
    )
    return f'<fieldset><legend class="hidden">{label}</legend>{boxes}</fieldset>'


def _select(label: str, name: str, options: list[tuple[str, str]], present: list[str]) -> str:
    listed = "".join(
        f'<option value="{value}">{title} ({present.count(value)})</option>'
        for value, title in options
        if value in present
    )
    listed = f'<option value="">All</option>{listed}'
    return f'<label>{label} <select name="{name}">{listed}</select></label>'


def _finding(number: int, finding: Finding, quick: bool) -> str:
    raised_as = [finding.category, *finding.also_raised_as]
    tags = [", ".join(category.title for category in raised_as)]
    tags += [f"{finding.effort} effort", f"{finding.confidence} confidence"]
    if quick:
        tags.append("quick win")
    if not finding.challenged:
        tags.append("not challenged")
    where = place(finding)
    parts = [
        f'<details class="finding {finding.level}" id="finding-{number}" '
        f'data-level="{finding.level}" data-category="{" ".join(raised_as)}" '
        f'data-effort="{finding.effort}">',
        f'<summary><span class="number">{number}</span><span class="main">',
        f'<span class="title">{_prose(finding.title)}</span>',
        f'<span class="tags"><b>{finding.level.title}</b> · {" · ".join(tags)}</span>',
        f"<code>{escape(where)}</code>" if where else "",
        "</span></summary>",
        f"<h3>Why it matters</h3><p>{_prose(finding.why_it_matters)}</p>",
        f"<h3>What to do</h3><p>{_prose(finding.what_to_do)}</p>",
        "<h3>Evidence</h3>",
        *(_evidence(item) for item in finding.evidence),
    ]
    if finding.includes:
        parts.append(f"<h3>Also covers</h3>{_list(finding.includes)}")
    return "\n".join([*parts, "</details>"])


def _evidence(item: Evidence) -> str:
    if item.kind is EvidenceKind.OBSERVATION:
        path = f"<code>{escape(item.path)}</code>: " if item.path else ""
        return f"<p>{path}{_prose(item.text)}</p>"
    text = escape(item.text.strip("\n"))
    return f"<p><code>{escape(item.path)}:{item.line}</code></p><pre>{text}</pre>"
