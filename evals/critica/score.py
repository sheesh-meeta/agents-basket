"""Scores a critique of the sample project against the flaws planted in it.

Run Critica on `evals/critica/sample_project`, then:

    uv run python evals/critica/score.py critica-report/critique.json

For another project, add its list of known bugs, such as `evals/critica/real_projects/koa.json`.

A finding counts as catching a flaw when its evidence points at the flaw's lines and its text uses
one of the flaw's words. An order is only called wrong when one flaw is clearly more urgent.
A finding that only shares the lines is listed for you to judge. This is a
rough check, so read the matches as well as the totals.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from agents_basket.agents.critica import Critique, Finding

NEARBY_LINES = 1


def points_at(finding: Finding, target: dict) -> bool:
    for item in finding.evidence:
        first, last = target["places"].get(item.path, (0, 0))
        if last and first - NEARBY_LINES <= item.line <= last + NEARBY_LINES:
            return True
    return False


def is_about(finding: Finding, target: dict) -> bool:
    text = " ".join([finding.title, *finding.includes, finding.impact, finding.explanation]).lower()
    return points_at(finding, target) and any(word in text for word in target["words"])


def score(critique: Critique, expected: dict) -> dict[str, list[str]]:
    findings = critique.findings
    result: dict[str, list[str]] = {
        "caught": [], "ranked too low": [], "missed": [], "out of order": [],
        "false alarms": [], "to judge by hand": []
    }  # fmt: skip
    explained: list[Finding] = []
    places: list[tuple[int, int, str]] = []
    for flaw in expected["planted"]:
        matches = [finding for finding in findings if is_about(finding, flaw)]
        explained += matches
        if not matches:
            near = [finding.title for finding in findings if points_at(finding, flaw)]
            hint = f" (same lines, other subject: {'; '.join(near)})" if near else ""
            result["missed"].append(flaw["name"] + hint)
            continue
        low = min(finding.level.rank for finding in matches) > flaw["level_at_most"]
        places.append((findings.index(matches[0]), flaw["level_at_most"], flaw["name"]))
        titles = "; ".join(finding.title for finding in matches)
        result["ranked too low" if low else "caught"].append(f"{flaw['name']} <- {titles}")
    for place, urgency, name in places:
        above = [other for spot, less, other in places if spot < place and less >= urgency + 2]
        result["out of order"] += [f"{name} should come before: {other}" for other in above]
    for finding in findings:
        if finding in explained:
            continue
        decoy = next((d for d in expected["decoys"] if is_about(finding, d)), None)
        if decoy:
            result["false alarms"].append(f"{finding.title} (but: {decoy['name']})")
        else:
            result["to judge by hand"].append(finding.title)
    return result


def main() -> None:
    critique = Critique.model_validate_json(Path(sys.argv[1]).read_text(encoding="utf-8"))
    known = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("expected.json")
    expected = json.loads(known.read_text(encoding="utf-8"))
    for heading, items in score(critique, expected).items():
        print(f"{heading}: {len(items)}")
        for item in items:
            print(f"  - {item}")


if __name__ == "__main__":
    main()
