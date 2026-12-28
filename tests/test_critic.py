import asyncio
import json
from pathlib import Path

import pytest

from agents_basket.agents.critic import Category, Critic, CritiqueRequest, Level
from agents_basket.agents.critic.evidence import find_quote
from agents_basket.agents.critic.models import (
    CriticNotes,
    Critique,
    DraftFinding,
    Evidence,
    Overlaps,
    SkepticNotes,
    Understanding,
    Verdict,
)
from agents_basket.agents.critic.report import to_markdown
from agents_basket.core import Budget, Reply, RunContext, TaskFailed

SAMPLE = Path(__file__).parents[1] / "evals" / "critic" / "sample_project"
READING = Understanding(
    summary="A booking service.", objective="Fewer missed visits.", design="Flask and SQLite.",
    assumptions=["One clinic"], keep=["SQLite is enough"],
)  # fmt: skip


def draft(title, category=Category.SECURITY, level=Level.FIX_SOON, confidence="high", **evidence):
    proof = {"kind": "quote", "path": "clinic/store.py", "line": 1, "text": "import sqlite3"}
    return DraftFinding(
        title=title, category=category, level=level, confidence=confidence,
        evidence=[Evidence(**{**proof, **evidence})],
        why_it_matters="It matters.", what_to_do="Change it.",
    )  # fmt: skip


class ScriptedRuntime:
    """Gives prepared answers, by task name. An exception in place of an answer is raised."""

    def __init__(self, cost=0.1, **answers):
        self.cost = cost
        self.answers = answers
        self.tasks = []

    async def run(self, task, limit_usd):
        self.tasks.append((task, limit_usd))
        key = task.name.replace(" ", "_")
        empty = {
            Understanding: READING,
            CriticNotes: CriticNotes(findings=[], questions=[]),
            SkepticNotes: SkepticNotes(verdicts=[]),
            Overlaps: Overlaps(groups=[], questions=[]),
        }
        answer = self.answers.get(key, empty[task.output_type])
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, self.cost)


def criticize(runtime, budget=5.0, **request):
    context = RunContext(runtime, Budget(budget))
    request = CritiqueRequest(**{"target": str(SAMPLE), **request})
    return asyncio.run(Critic().run(request, context))


def notes(*findings, questions=()):
    return CriticNotes(findings=list(findings), questions=list(questions))


def verdict(number, ruling, level=Level.FIX_SOON):
    return Verdict(finding=number, ruling=ruling, level=level, reason="Checked the callers.")


def test_findings_are_checked_challenged_and_ranked():
    runtime = ScriptedRuntime(
        criticize_risk_and_cost=notes(
            draft("Real", line=30, text="LIKE '%{name}%'"),
            draft("Invented", text="this text is not in the file"),
            draft("Wrong"),
            draft("Exaggerated", level=Level.FIX_NOW),
            draft("Urgent", level=Level.FIX_NOW),
            draft("A guess", confidence="low"),
        ),
        challenge=SkepticNotes(
            verdicts=[
                verdict(1, "stands"),
                verdict(2, "refuted"),
                verdict(3, "overstated", Level.IMPROVE),
                # The skeptic may not make a finding more or less urgent when it stands.
                verdict(4, "stands", Level.CONSIDER),
                verdict(5, "stands"),
            ]
        ),
    )
    critique = criticize(runtime)

    assert [(f.title, f.level) for f in critique.findings] == [
        ("Urgent", Level.FIX_NOW),
        ("Real", Level.FIX_SOON),
        ("Exaggerated", Level.IMPROVE),
    ]
    assert critique.findings[1].evidence[0].line == 37
    assert {d.title for d in critique.dropped} == {"Invented", "Wrong", "A guess"}
    assert critique.objective_was_inferred
    # One reading, four critics, one skeptic and one search for overlaps.
    assert critique.cost_usd == pytest.approx(0.7)


def test_a_failed_critic_is_reported_as_a_gap():
    runtime = ScriptedRuntime(
        criticize_code=TaskFailed("it ran out", cost_usd=0.3),
        criticize_upkeep=notes(draft("No proof", Category.TESTS)),
        challenge=TaskFailed("it stopped"),
    )
    critique = criticize(runtime)
    assert [f.challenged for f in critique.findings] == [False]
    assert "Project structure and Correctness and syntax: it ran out." in critique.not_examined
    assert any("not challenged" in gap for gap in critique.not_examined)
    assert critique.cost_usd == pytest.approx(0.7)
    assert "## Gaps in this critique" in to_markdown(critique)


def test_no_critique_is_better_than_an_empty_one():
    failures = {
        f"criticize_{name}": TaskFailed("no model")
        for name in ("purpose_and_design", "code", "risk_and_cost", "upkeep")
    }
    with pytest.raises(TaskFailed, match="no critic could finish"):
        criticize(ScriptedRuntime(**failures))


def test_focus_limits_the_critics_and_their_categories():
    outside = draft("Slow", Category.EFFICIENCY)
    runtime = ScriptedRuntime(criticize_risk_and_cost=notes(draft("Open", line=1), outside))
    critique = criticize(runtime, focus=[Category.SECURITY])
    assert [task.name for task, _ in runtime.tasks] == [
        "understand", "criticize risk and cost", "challenge",
    ]  # fmt: skip
    assert [f.title for f in critique.findings] == ["Open"]


def test_limits_add_up_to_no_more_than_the_budget():
    runtime = ScriptedRuntime(
        cost=0.0,
        criticize_code=notes(draft("One", Category.CORRECTNESS)),
        criticize_upkeep=notes(draft("Two", Category.TESTS)),
    )
    criticize(runtime, budget=2.0)
    limits = [limit for _, limit in runtime.tasks]
    assert sum(limits[:5]) <= 2.0
    challenges, combine = limits[5:7], limits[7]
    assert sum(challenges) == pytest.approx(2.0 * 0.95)
    assert combine <= 2.0


def test_author_input_and_withheld_names_reach_the_critics(tmp_path):
    (tmp_path / "a.py").write_text("x = 1")
    (tmp_path / ".env").write_text("TOKEN=abc")
    runtime = ScriptedRuntime()
    criticize(runtime, target=str(tmp_path), objective="Win", constraints="Two people")
    for task, _ in runtime.tasks:
        assert "Win" in task.prompt and "Two people" in task.prompt
        assert ".env" in task.prompt and "TOKEN=abc" not in task.prompt


def test_findings_about_the_same_problem_are_joined():
    runtime = ScriptedRuntime(
        criticize_code=notes(
            draft("No validation", Category.CORRECTNESS, Level.IMPROVE),
            draft("Unrelated", Category.STRUCTURE),
        ),
        criticize_risk_and_cost=notes(draft("Input is trusted", line=5, text="CREATE TABLE")),
        # 9 does not exist, a group of one means nothing, and 1 is already in a group.
        combine=Overlaps(
            groups=[{"findings": [1, 3, 9]}, {"findings": [2]}, {"findings": [1, 2]}],
            questions=["Who signs in?"],
        ),
    )
    critique = criticize(runtime)
    assert [f.title for f in critique.findings] == ["Unrelated", "Input is trusted"]
    joined = critique.findings[1]
    assert joined.includes == ["No validation"]
    assert joined.also_raised_as == [Category.CORRECTNESS]
    assert len(joined.evidence) == 2
    assert critique.questions == ["Who signs in?"]
    assert "- No validation" in to_markdown(critique)


def test_joined_findings_do_not_repeat_the_same_lines():
    table = "CREATE TABLE IF NOT EXISTS bookings (\n    id INTEGER PRIMARY KEY,"
    runtime = ScriptedRuntime(
        criticize_code=notes(
            draft("Whole table", Category.CORRECTNESS, Level.FIX_NOW, line=5, text=table),
            draft("One line of it", Category.CORRECTNESS, line=5, text="EXISTS bookings"),
            draft("Elsewhere", Category.CORRECTNESS, line=30, text="LIKE '%{name}%'"),
        ),
        combine=Overlaps(groups=[{"findings": [1, 2, 3]}], questions=[]),
    )
    evidence = criticize(runtime).findings[0].evidence
    assert [item.line for item in evidence] == [5, 37]


def test_findings_stay_separate_when_combining_fails():
    findings = notes(draft("One", Category.TESTS), draft("Two", Category.TESTS))
    runtime = ScriptedRuntime(criticize_upkeep=findings, combine=TaskFailed("it stopped"))
    critique = criticize(runtime)
    assert len(critique.findings) == 2
    assert critique.not_examined == ["Findings may repeat each other: it stopped."]


@pytest.mark.parametrize(
    ("quote", "near", "line"),
    [
        ("def b():", 0, 3),
        ("return 1", 1, 2),
        ("return 1", 9, 6),
        ("def b():\n  return   2", 0, 3),
        ("     3\tdef b():\n     4\t    return 2", 0, 3),
        ("return 3", 0, None),
        ("b", 0, None),
    ],
)
def test_quotes_are_found_whatever_their_spacing(tmp_path, quote, near, line):
    file = tmp_path / "a.py"
    file.write_text("def a():\n    return 1\ndef b():\n    return 2\n\n    return 1\n")
    assert find_quote(quote, file, near) == line


def test_the_report_keeps_quotes_inside_their_block():
    runtime = ScriptedRuntime(
        criticize_upkeep=notes(draft("Docs", Category.OPERATIONS), questions=["Who runs it?"])
    )
    critique = criticize(runtime)
    critique.findings[0].evidence[0].text = "```\n# Not a heading\n```"
    text = to_markdown(critique)
    assert "````\n```\n# Not a heading\n```\n````" in text
    assert "- Who runs it?" in text
    assert Critique.model_validate(json.loads(critique.model_dump_json())) == critique


def test_a_parent_agent_can_run_the_critic():
    class Fixer:
        name = "fixer"
        description = "Plans fixes for what the critic finds."

        async def run(self, request, context):
            critique = await Critic().run(request, context.child(limit_usd=2))
            return critique.findings[0].what_to_do

    runtime = ScriptedRuntime(criticize_upkeep=notes(draft("Docs", Category.OPERATIONS)))
    context = RunContext(runtime, Budget(5))
    plan = asyncio.run(Fixer().run(CritiqueRequest(target=str(SAMPLE)), context))
    assert plan == "Change it."
    assert context.budget.spent_usd == pytest.approx(0.6)
    assert max(limit for _, limit in runtime.tasks) <= 2
