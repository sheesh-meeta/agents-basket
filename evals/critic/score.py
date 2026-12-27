"""Scores a critique of the sample project against the flaws planted in it.

Run the critic on `evals/critic/sample_project`, then:

    uv run python evals/critic/score.py critic-report/critique.json

A finding counts as catching a flaw when its evidence points at the flaw's lines, so read the
matches as well as the totals.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from agents_basket.agents.critic import Critique, Finding

NEARBY_LINES = 1


def points_at(finding: Finding, place: dict) -> bool:
    first, last = place["lines"]
    return any(
        item.path == place["path"] and first - NEARBY_LINES <= item.line <= last + NEARBY_LINES
        for item in finding.evidence
    )


def score(critique: Critique, expected: dict) -> dict[str, list[str]]:
    findings = critique.findings
    result: dict[str, list[str]] = {
        "caught": [], "ranked too low": [], "missed": [], "false alarms": [], "to judge by hand": []
    }  # fmt: skip
    explained: list[Finding] = []
    for flaw in expected["planted"]:
        matches = [finding for finding in findings if points_at(finding, flaw)]
        explained += matches
        if not matches:
            result["missed"].append(flaw["name"])
            continue
        best = min(matches, key=lambda finding: finding.level.rank)
        found = f"{flaw['name']} <- {best.title}"
        low = best.level.rank > flaw["level_at_most"]
        result["ranked too low" if low else "caught"].append(found)
    for finding in findings:
        if finding in explained:
            continue
        decoy = next((d for d in expected["decoys"] if points_at(finding, d)), None)
        if decoy:
            result["false alarms"].append(f"{finding.title} (but: {decoy['name']})")
        else:
            result["to judge by hand"].append(finding.title)
    return result


def main() -> None:
    critique = Critique.model_validate_json(Path(sys.argv[1]).read_text(encoding="utf-8"))
    expected = json.loads(Path(__file__).with_name("expected.json").read_text(encoding="utf-8"))
    for heading, items in score(critique, expected).items():
        print(f"{heading}: {len(items)}")
        for item in items:
            print(f"  - {item}")


if __name__ == "__main__":
    main()
