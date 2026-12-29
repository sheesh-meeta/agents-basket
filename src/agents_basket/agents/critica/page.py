"""Writes a critique as one HTML page that can be filtered and needs no internet connection."""

from __future__ import annotations

import re
from base64 import b64encode
from collections.abc import Iterable
from hashlib import sha256
from html import escape
from importlib.resources import files

from .models import Category, Critique, Effort, Evidence, EvidenceKind, Finding, Level
from .report import LEVEL_MEANING, by_level, closing_notes, labels, progress


def to_html(critique: Critique) -> str:
    """Everything in a critique can come from the criticized project, so all of it is escaped."""
    style = _asset("page.css")
    script = _asset("page.js")
    # Only this exact script may run, so markup that slipped through could still do nothing.
    policy = (
        f"default-src 'none'; style-src 'sha256-{_hash(style)}'; "
        f"script-src 'sha256-{_hash(script)}'; base-uri 'none'; form-action 'none'"
    )
    inferred = " (inferred)" if critique.objective_was_inferred else ""
    body = [
        "<header>",
        "<h1>Critique</h1>",
        f'<p class="target">{escape(critique.target)}</p>',
        f"<p><strong>Objective{inferred}:</strong> {_prose(critique.understanding.objective)}</p>",
        "</header>",
    ]
    for heading, items in (
        ("This is a partial critique. It used these filters:", critique.scope),
        ("Gaps in this critique", critique.not_examined),
    ):
        if items:
            body.append(f'<div class="notice"><strong>{heading}</strong>{_list(items)}</div>')
    if critique.case_against:
        body.insert(-1, f'<p class="case">{_prose(critique.case_against)}</p>')
    if compared := progress(critique):
        body.append(f"<p>{compared}</p>")
    if critique.findings:
        body += [_filters(critique.findings), '<p id="count" role="status"></p>']
    else:
        body.append("<p>No problems survived checking.</p>")
    for level, findings in by_level(critique):
        body += [
            f'<section class="level {level}">',
            f'<h2><span class="badge">{level.title}</span> {LEVEL_MEANING[level]}</h2>',
            *(_finding(number, finding) for number, finding in findings),
            "</section>",
        ]
    for heading, items in (("Fixed", critique.fixed), ("Accepted by you", critique.accepted)):
        if items:
            told = [f"{item.number}. {item.title} {item.note}" for item in items]
            body.append(f"<section><h2><strong>{heading}</strong></h2>{_list(told)}</section>")
    notes = "<br>".join(escape(line) for line in closing_notes(critique)[0].splitlines())
    body.append(f"<footer>{notes}</footer>")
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
            _choices("Urgency", "level", levels, [f.level for f in findings]),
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
        f' <span class="badge">{title}</span> {present.count(value)}</label>'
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


def _finding(number: int, finding: Finding) -> str:
    raised_as = " ".join([finding.category, *finding.also_raised_as])
    parts = [
        f'<details class="finding" id="finding-{number}" data-level="{finding.level}" '
        f'data-category="{raised_as}" data-effort="{finding.effort}">',
        f'<summary><span class="number">{number}</span><span class="main">',
        f'<span class="title">{_prose(finding.title)}</span>',
        f"<span>{_prose(finding.impact)}</span>",
        f'<span class="labels"><span class="badge">{finding.level.title}</span> ',
        f"{' · '.join(labels(finding))}</span>",
        f'<span class="note">{_prose(finding.note)}</span>' if finding.note else "",
        "</span></summary>",
        f"<h3>What to do</h3><p>{_prose(finding.what_to_do)}</p>",
        f"<h3>How it happens</h3><p>{_prose(finding.explanation)}</p>",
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
