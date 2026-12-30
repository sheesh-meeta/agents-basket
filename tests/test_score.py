"""The planted flaws must stay where the answer key says they are."""

import importlib.util
import json
from pathlib import Path

import pytest

FOLDER = Path(__file__).parents[1] / "evals" / "critica"
KEY = json.loads((FOLDER / "expected.json").read_text())
LANDMARKS = {
    "Reminders are printed, never sent": "print(f",
    "SQL injection in patient search": "LIKE '%{name}%'",
    "Any patient can cancel any booking": "DELETE FROM bookings",
    "Two requests can take the same slot": "INSERT INTO bookings",
    "Day sheet runs one query per booking": "for row in rows",
    "Double booking test passes without the check": "pass",
    "bookings_by_ids only builds placeholders, so it is safe": "IN ({marks})",
    "The run steps leave out the required secret key": "CLINIC_SECRET_KEY",
    "The reminder query is built from the clock, so it is safe": "strftime",
}


@pytest.mark.parametrize("place", KEY["planted"] + KEY["decoys"], ids=lambda p: p["name"])
def test_answer_key_points_at_the_flaw(place):
    path, (first, last) = next(iter(place["places"].items()))
    lines = (FOLDER / "sample_project" / path).read_text().splitlines()
    assert LANDMARKS[place["name"]] in "\n".join(lines[first - 1 : last])


@pytest.mark.parametrize(
    "file", sorted((FOLDER / "real_projects").glob("*.json")), ids=lambda f: f.stem
)
def test_known_bugs_can_be_scored(file):
    key = json.loads(file.read_text())
    assert len(key["commit"]) == 40
    for bug in key["planted"]:
        assert bug["words"] and bug["fix"].startswith(key["repository"])
        assert all(first <= last for first, last in bug["places"].values())


def test_scoring():
    from test_critica import ScriptedRuntime, criticize, draft, notes

    spec = importlib.util.spec_from_file_location("score", FOLDER / "score.py")
    score = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(score)

    injection = draft("SQL injection", text="WHERE name LIKE '%{name}%'")
    decoy = draft("Another injection", text="WHERE id IN ({marks})")
    unused = draft("Nothing calls this", text="def day_sheet(db, day):")
    raised = notes(injection, decoy, unused, draft("Other"))
    runtime = ScriptedRuntime(criticize_risk_and_cost=raised)
    result = score.score(criticize(runtime), KEY)
    assert {name: len(items) for name, items in result.items()} == {
        "caught": 1, "ranked too low": 0, "missed": 6, "out of order": 0,
        "false alarms": 1, "to judge by hand": 2,
    }  # fmt: skip
    assert any("other subject: Nothing calls this" in item for item in result["missed"])
