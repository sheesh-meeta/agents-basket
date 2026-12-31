"""The `critica` command."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from pathlib import Path

from pydantic import ValidationError

from ...core import Budget, RunContext, TaskFailed
from ...core.claude_runtime import ClaudeRuntime
from .agent import Critica
from .models import Category, CritiqueRequest, Level, Stage, Strictness
from .page import to_html
from .record import accept, restart
from .report import count_findings, progress, to_markdown, to_table
from .source import (
    RECORD_FILE,
    REPORT_FOLDER,
    NothingChanged,
    SourceError,
    open_source,
    project_of,
)

# The cheapest model. On the sample project it caught as much as a dearer one.
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_BUDGET_USD = 1.0
SHORT_NAMES = ", ".join(name.lower() for name in Category.__members__)
LEVEL_NAMES = ", ".join(level.replace("_", "-") for level in Level)


def dollars(text: str) -> float:
    amount = float(text)
    if not 0 < amount < float("inf"):
        raise argparse.ArgumentTypeError("must be greater than zero")
    return amount


def _categories(text: str) -> list[Category]:
    """Parse categories separated by commas. The start of a name, or of a word in it, is enough."""
    found = []
    for word in text.split(","):
        name = word.strip().lower().replace("-", "_").replace(" ", "_")
        matches = [
            category
            for category in Category
            if name
            and (category.startswith(name) or any(w.startswith(name) for w in category.split("_")))
        ]
        if len(matches) != 1:
            raise argparse.ArgumentTypeError(f"'{word.strip()}' is not one of: {SHORT_NAMES}")
        found += matches
    return found


def _level(text: str) -> Level:
    try:
        return Level(text.lower().replace("-", "_"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be one of: {LEVEL_NAMES}") from None


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="critica",
        description="Criticize a software project or design, and rank what to improve first.",
    )
    parser.add_argument("target", help="a project folder, one of its code files, a "
                        "design document or a GitHub link")  # fmt: skip
    parser.add_argument("--objective", help="what the project is meant to achieve")
    parser.add_argument("--constraints", help="for example team size, deadline or expected load")
    parser.add_argument("--stage", type=Stage, choices=list(Stage), metavar="STAGE",
                        help=", ".join(Stage))  # fmt: skip
    parser.add_argument("--strictness", type=Strictness, choices=list(Strictness),
                        default=Strictness.STRICT, metavar="LEVEL",
                        help=", ".join(Strictness) + " (default: strict)")  # fmt: skip
    parser.add_argument("--budget", type=dollars, default=DEFAULT_BUDGET_USD, metavar="USD",
                        help="stop near this many US dollars (default: 1)")  # fmt: skip
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"default: {DEFAULT_MODEL}")
    parser.add_argument("--judge-model", metavar="MODEL",
                        help="another model to test the findings (default: the same)")  # fmt: skip
    parser.add_argument("--out", type=Path, default=Path(REPORT_FOLDER), metavar="FOLDER",
                        help=f"where to write the reports (default: {REPORT_FOLDER})")  # fmt: skip
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would be read, without using a model")  # fmt: skip

    parser.add_argument("--no-record", action="store_true",
                        help=f"do not keep {RECORD_FILE} in the project")  # fmt: skip
    filters = parser.add_argument_group("filters", "Optional. They can be combined.")
    filters.add_argument("--focus", type=_categories, action="extend", default=[],
                         metavar="CATEGORIES",
                         help=f"only these, separated by commas: {SHORT_NAMES}")  # fmt: skip
    filters.add_argument("--skip", type=_categories, action="extend", default=[],
                         metavar="CATEGORIES", help="all categories except these")  # fmt: skip
    filters.add_argument("--path", action="append", default=[], dest="paths", metavar="PATH",
                         help="only findings about this file, folder or pattern such as '*.sql'. "
                         "Can be repeated")  # fmt: skip
    filters.add_argument("--since", metavar="REF",
                         help="only findings about files changed since this git branch, tag or "
                         "commit. Needs a local folder")  # fmt: skip
    filters.add_argument("--min-level", type=_level, metavar="LEVEL",
                         help=f"leave out less urgent findings: {LEVEL_NAMES}")  # fmt: skip
    filters.add_argument("--top", type=_positive, metavar="N",
                         help="only the N most urgent findings")  # fmt: skip
    return parser


def _accept(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="critica accept",
        description="Decide to live with a finding. Later critiques test whether the reason still "
        "holds, and reopen the finding if it does not.",
    )
    parser.add_argument("number", type=int, help="the number of the finding")
    parser.add_argument("--because", required=True, metavar="REASON", help="why it is acceptable")
    parser.add_argument("--project", type=Path, default=Path(), metavar="FOLDER",
                        help="default: the current folder")  # fmt: skip
    options = parser.parse_args(arguments)
    if not options.because.strip():
        parser.error("give a reason, because Critica tests it later")
    try:
        issue = accept(options.project.expanduser(), options.number, options.because)
    except (SourceError, OSError) as error:
        print(f"critica: {error}", file=sys.stderr)
        return 1
    print(f"Accepted {issue.number}. {issue.finding.title}")
    return 0


def _restart(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="critica restart",
        description="Put the record of a project away and begin again at version 1. For a rewrite, "
        "a new goal or a new owner. Everything is forgotten, also what was accepted.",
    )
    parser.add_argument("--project", type=Path, default=Path(), metavar="FOLDER",
                        help="default: the current folder")  # fmt: skip
    options = parser.parse_args(arguments)
    try:
        old = restart(options.project.expanduser())
    except (SourceError, OSError) as error:
        print(f"critica: {error}", file=sys.stderr)
        return 1
    print(f"The old record is in {old}." if old else "There is no record yet.")
    return 0


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments[:1] == ["accept"]:
        return _accept(arguments[1:])
    if arguments[:1] == ["restart"]:
        return _restart(arguments[1:])
    options = _parser().parse_args(arguments)
    budget = Budget(options.budget)
    if not options.paths and (found := project_of(Path(options.target).expanduser())):
        options.target, options.paths = str(found[0]), [found[1]]
    try:
        request = CritiqueRequest(
            target=options.target,
            objective=options.objective,
            constraints=options.constraints,
            stage=options.stage,
            strictness=options.strictness,
            focus=options.focus,
            skip=options.skip,
            paths=options.paths,
            since=options.since,
            min_level=options.min_level,
            top=options.top,
            record=not options.no_record and Path(options.target).expanduser().is_dir(),
        )
        if options.dry_run:
            with open_source(request.target, request.paths, request.since) as source:
                print(source.map.describe())
            return 0
        # Check that the reports can be written before paying for the run.
        options.out.mkdir(parents=True, exist_ok=True)
        print(f"Using {options.model}. Stops near ${options.budget:.2f}.", file=sys.stderr)
        context = RunContext(
            runtime=ClaudeRuntime(model=options.model),
            budget=budget,
            progress=lambda message: print(message, file=sys.stderr),
        )
        critique = asyncio.run(Critica(options.judge_model).run(request, context))
    except ValidationError as error:
        reasons = "; ".join(item["msg"].removeprefix("Value error, ") for item in error.errors())
        print(f"critica: {reasons}", file=sys.stderr)
        return 1
    except NothingChanged as error:
        print(f"{error} There is nothing to criticize.")
        return 0
    except (SourceError, TaskFailed, OSError) as error:
        spent = f"\nAbout ${budget.spent_usd:.2f} was spent." if budget.spent_usd else ""
        print(f"critica: {error}{spent}", file=sys.stderr)
        return 1

    reports = {
        "critique.json": critique.model_dump_json(indent=2),
        "critique.md": to_markdown(critique),
        "critique.html": to_html(critique),
    }
    for name, text in reports.items():
        (options.out / name).write_text(text, encoding="utf-8")
    if critique.findings:
        print(f"\n{to_table(critique, shutil.get_terminal_size().columns)}\n")
    if critique.case_against:
        print(f"{critique.case_against}\n")
    found = f"{count_findings(len(critique.findings))}, about ${critique.cost_usd:.2f}."
    print(f"{found} {progress(critique)}".rstrip())
    if critique.not_examined:
        print("This critique has gaps:")
        print("\n".join(f"- {gap}" for gap in critique.not_examined))
    print(f"Read it in a browser: {options.out / 'critique.html'}")
    print(f"Or as text: {options.out / 'critique.md'}")
    if critique.version is not None:
        print(f"Version {critique.version} is on record in {Path(options.target) / RECORD_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
