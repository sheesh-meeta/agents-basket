"""The `critic` command."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from ...core import Budget, RunContext, TaskFailed
from ...core.claude_runtime import ClaudeRuntime
from .agent import Critic
from .models import Category, CritiqueRequest, Stage, Strictness
from .report import count_findings, to_markdown
from .source import SourceError, open_source

# On the sample project this caught as much as a model that cost about eleven times more.
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_BUDGET_USD = 1.0


def _dollars(text: str) -> float:
    amount = float(text)
    if not 0 < amount < float("inf"):
        raise argparse.ArgumentTypeError("must be greater than zero")
    return amount


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="critic",
        description="Criticize a software project or design, and rank what to improve first.",
    )
    parser.add_argument("target", help="a project folder, a design document or a GitHub link")
    parser.add_argument("--objective", help="what the project is meant to achieve")
    parser.add_argument("--constraints", help="for example team size, deadline or expected load")
    parser.add_argument("--stage", type=Stage, choices=list(Stage), metavar="STAGE",
                        help=", ".join(Stage))  # fmt: skip
    parser.add_argument("--focus", type=Category, choices=list(Category), nargs="+", default=[],
                        metavar="CATEGORY", help="only these: " + ", ".join(Category))  # fmt: skip
    parser.add_argument("--strictness", type=Strictness, choices=list(Strictness),
                        default=Strictness.STRICT, metavar="LEVEL",
                        help=", ".join(Strictness) + " (default: strict)")  # fmt: skip
    parser.add_argument("--budget", type=_dollars, default=DEFAULT_BUDGET_USD, metavar="USD",
                        help="stop near this many US dollars (default: 1)")  # fmt: skip
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"default: {DEFAULT_MODEL}")
    parser.add_argument("--out", type=Path, default=Path("critic-report"), metavar="FOLDER",
                        help="where to write critique.md and critique.json")  # fmt: skip
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would be read, without using a model")  # fmt: skip
    return parser


def main(arguments: list[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    try:
        if options.dry_run:
            with open_source(options.target) as source:
                print(source.map.describe())
            return 0
        request = CritiqueRequest(
            target=options.target,
            objective=options.objective,
            constraints=options.constraints,
            stage=options.stage,
            focus=options.focus,
            strictness=options.strictness,
        )
        context = RunContext(
            runtime=ClaudeRuntime(model=options.model),
            budget=Budget(options.budget),
            progress=lambda message: print(message, file=sys.stderr),
        )
        critique = asyncio.run(Critic().run(request, context))
    except (SourceError, TaskFailed) as error:
        print(f"critic: {error}", file=sys.stderr)
        return 1

    options.out.mkdir(parents=True, exist_ok=True)
    markdown = options.out / "critique.md"
    markdown.write_text(to_markdown(critique), encoding="utf-8")
    (options.out / "critique.json").write_text(critique.model_dump_json(indent=2), encoding="utf-8")
    found = count_findings(len(critique.findings))
    print(f"{found}, about ${critique.cost_usd:.2f}. See {markdown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
