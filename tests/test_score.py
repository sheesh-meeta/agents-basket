"""The planted flaws must stay where the answer key says they are."""

import importlib.util
import json
from pathlib import Path

import pytest

FOLDER = Path(__file__).parents[1] / "evals" / "critic"
KEY = json.loads((FOLDER / "expected.json").read_text())
LANDMARKS = {
    "Reminders are printed, never sent": "print(f",
    "SQL injection in patient search": "LIKE '%{name}%'",
    "Any patient can cancel any booking": "DELETE FROM bookings",
    "Two requests can take the same slot": "INSERT INTO bookings",
    "Day sheet runs one query per booking": "for row in rows",
    "Double booking test passes without the check": "pass",
    "bookings_by_ids builds placeholders only, so it is safe": "IN ({marks})",
    "The secret key comes from the environment": "CLINIC_SECRET_KEY",
}


@pytest.mark.parametrize("place", KEY["planted"] + KEY["decoys"], ids=lambda p: p["name"])
def test_answer_key_points_at_the_flaw(place):
    lines = (FOLDER / "sample_project" / place["path"]).read_text().splitlines()
    first, last = place["lines"]
    assert LANDMARKS[place["name"]] in "\n".join(lines[first - 1 : last])


def test_scoring():
    from test_critic import ScriptedRuntime, criticize, draft, notes

    spec = importlib.util.spec_from_file_location("score", FOLDER / "score.py")
    score = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(score)

    injection = draft("Injection", text="WHERE name LIKE '%{name}%'")
    decoy = draft("Another injection", text="WHERE id IN ({marks})")
    runtime = ScriptedRuntime(criticize_risk_and_cost=notes(injection, decoy, draft("Other")))
    result = score.score(criticize(runtime), KEY)
    assert {name: len(items) for name, items in result.items()} == {
        "caught": 1, "ranked too low": 0, "missed": 5, "false alarms": 1, "to judge by hand": 1,
    }  # fmt: skip
