import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agents_basket.agents.critica import Category, Critica, CritiqueRequest, Level
from agents_basket.agents.critica.evidence import find_quote
from agents_basket.agents.critica.models import (
    CloseNotes,
    CriticNotes,
    Critique,
    DraftFinding,
    Evidence,
    Overlaps,
    Rechecks,
    SkepticNotes,
    Traced,
    Understanding,
    Use,
    Uses,
    Verdict,
)
from agents_basket.agents.critica.page import to_html
from agents_basket.agents.critica.reading import parts_of
from agents_basket.agents.critica.report import to_markdown, to_table
from agents_basket.agents.critica.source import open_source
from agents_basket.core import Budget, Reply, RunContext, TaskFailed

SAMPLE = Path(__file__).parents[1] / "evals" / "critica" / "sample_project"
READING = Understanding(
    summary="A booking service.", objective="Fewer missed visits.", design="Flask and SQLite.",
)  # fmt: skip


def draft(
    title, category=Category.SECURITY, level=Level.FIX_SOON, confidence="high", effort="small",
    **evidence,
):  # fmt: skip
    proof = {"kind": "quote", "path": "clinic/store.py", "line": 1, "text": "import sqlite3"}
    return DraftFinding(
        title=title, category=category, level=level, confidence=confidence,
        evidence=[Evidence(**{**proof, **evidence})],
        impact="It matters.", explanation="It adds up.", what_to_do="Change it.", effort=effort,
    )  # fmt: skip


class ScriptedRuntime:
    """Gives prepared answers, by task name. An exception in place of an answer is raised."""

    model = "scripted"

    def __init__(self, cost=0.1, **answers):
        self.cost = cost
        self.answers = answers
        self.tasks = []

    async def run(self, task, limit_usd):
        self.tasks.append((task, limit_usd))
        key = task.name.replace(" ", "_")
        empty = {
            Understanding: READING,
            CriticNotes: CriticNotes(findings=[]),
            CloseNotes: CloseNotes(traced=[], findings=[]),
            SkepticNotes: SkepticNotes(verdicts=[]),
            Overlaps: Overlaps(groups=[], order=[], case_against=""),
            Rechecks: Rechecks(answers=[]),
            Uses: Uses(uses=[]),
        }
        answer = self.answers.get(key, empty[task.output_type])
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, self.cost)


def criticize(runtime, budget=5.0, **request):
    context = RunContext(runtime, Budget(budget))
    request = CritiqueRequest(**{"target": str(SAMPLE), **request})
    return asyncio.run(Critica().run(request, context))


def notes(*findings):
    return CriticNotes(findings=list(findings))


def verdict(number, ruling, level=Level.FIX_SOON, confidence="high"):
    return Verdict(
        finding=number, ruling=ruling, level=level, confidence=confidence, reason="Checked it."
    )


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
                verdict(3, "overstated", Level.FIX_LATER),
                # The skeptic may not make a finding more or less urgent when it stands.
                verdict(4, "stands", Level.OPTIONAL),
                verdict(5, "stands"),
            ]
        ),
    )
    critique = criticize(runtime)

    assert [(f.title, f.level) for f in critique.findings] == [
        ("Urgent", Level.FIX_NOW),
        ("Real", Level.FIX_SOON),
        ("Exaggerated", Level.FIX_LATER),
    ]
    assert critique.findings[1].evidence[0].line == 37
    assert {d.title for d in critique.dropped} == {"Invented", "Wrong", "A guess"}
    assert critique.objective_was_inferred
    # One reading, four critics, two close readers, one skeptic and one search for overlaps.
    assert critique.cost_usd == pytest.approx(1.1)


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
    assert critique.cost_usd == pytest.approx(1.1)
    assert "Gaps in this critique:" in to_markdown(critique)


def test_no_critique_is_better_than_an_empty_one():
    failures = {
        f"criticize_{name}": TaskFailed("no model")
        for name in ("purpose_and_design", "code", "risk_and_cost", "upkeep")
    }
    failures |= dict.fromkeys(
        ("read_closely", "read_again", "read_once_more"), TaskFailed("no model")
    )
    with pytest.raises(TaskFailed, match="no critic could finish"):
        criticize(ScriptedRuntime(**failures))


def test_focus_limits_the_critics_and_their_categories():
    outside = draft("Slow", Category.EFFICIENCY)
    runtime = ScriptedRuntime(criticize_risk_and_cost=notes(draft("Open", line=1), outside))
    critique = criticize(runtime, focus=[Category.SECURITY])
    assert [task.name for task, _ in runtime.tasks] == [
        "understand", "list uses", "criticize risk and cost", "read closely", "read again",
        "read once more", "challenge",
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
    fixed = [
        limit for task, limit in runtime.tasks
        if task.name in ("understand", "list uses") or task.name.startswith("criticize")
    ]  # fmt: skip
    assert sum(fixed) == pytest.approx(2.0 * (0.12 + 0.06 + 0.25))
    challenges, combine = limits[-3:-1], limits[-1]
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
            draft("No validation", Category.CORRECTNESS, Level.FIX_LATER),
            draft("Unrelated", Category.STRUCTURE),
        ),
        criticize_risk_and_cost=notes(draft("Input is trusted", line=5, text="CREATE TABLE")),
        # 9 does not exist, a group of one means nothing, and 1 is already in a group.
        combine=Overlaps(
            groups=[{"findings": [1, 3, 9]}, {"findings": [2]}, {"findings": [1, 2]}],
            order=[],
            case_against="",
        ),
    )
    critique = criticize(runtime)
    assert [f.title for f in critique.findings] == ["Unrelated", "Input is trusted"]
    joined = critique.findings[1]
    assert joined.includes == ["No validation"]
    assert joined.also_raised_as == [Category.CORRECTNESS]
    assert len(joined.evidence) == 2
    assert "- No validation" in to_markdown(critique)


def test_the_comparison_orders_findings_within_a_level():
    runtime = ScriptedRuntime(
        criticize_code=notes(
            draft("A small one", Category.CORRECTNESS),
            draft("Dangerous", Category.CORRECTNESS, Level.FIX_NOW),
        ),
        criticize_upkeep=notes(draft("Hurts most", Category.TESTS), draft("Forgotten")),
        combine=Overlaps(groups=[], order=[3, 1, 2, 9, 3], case_against=""),
    )
    critique = criticize(runtime, focus=["correctness_and_syntax", "tests"])
    # The level still comes first, whatever the comparison says.
    assert [f.title for f in critique.findings] == ["Dangerous", "Hurts most", "A small one"]
    assert "place" not in critique.model_dump()["findings"][0]


def test_the_skeptic_can_only_make_a_finding_less_certain():
    runtime = ScriptedRuntime(
        criticize_upkeep=notes(
            *(draft(title, Category.TESTS) for title in ("Doubtful", "Partly", "Untested")),
            draft("Modest", Category.TESTS, confidence="medium"),
        ),
        challenge=SkepticNotes(
            verdicts=[
                verdict(1, "stands", confidence="low"),
                verdict(2, "stands", confidence="medium"),
                verdict(4, "stands", confidence="high"),
            ]
        ),
    )
    critique = criticize(runtime)
    assert {f.title: f.confidence for f in critique.findings} == dict.fromkeys(
        ["Partly", "Untested", "Modest"], "medium"
    )
    assert [(d.title, d.reason) for d in critique.dropped] == [("Doubtful", "Low confidence.")]


def test_joined_findings_do_not_repeat_the_same_lines():
    table = "CREATE TABLE IF NOT EXISTS bookings (\n    id INTEGER PRIMARY KEY,"
    runtime = ScriptedRuntime(
        criticize_code=notes(
            draft("Whole table", Category.CORRECTNESS, Level.FIX_NOW, line=5, text=table),
            draft("One line of it", Category.CORRECTNESS, line=5, text="EXISTS bookings"),
            draft("Elsewhere", Category.CORRECTNESS, line=30, text="LIKE '%{name}%'"),
        ),
        combine=Overlaps(groups=[{"findings": [1, 2, 3]}], order=[], case_against=""),
    )
    evidence = criticize(runtime).findings[0].evidence
    assert [item.line for item in evidence] == [5, 37]


def test_findings_stay_separate_when_combining_fails():
    findings = notes(draft("One", Category.TESTS), draft("Two", Category.TESTS))
    runtime = ScriptedRuntime(criticize_upkeep=findings, combine=TaskFailed("it stopped"))
    critique = criticize(runtime)
    assert len(critique.findings) == 2
    assert critique.not_examined == [
        "Findings may repeat each other, and were not compared to find the most urgent: it stopped."
    ]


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
    runtime = ScriptedRuntime(criticize_upkeep=notes(draft("Docs", Category.OPERATIONS)))
    critique = criticize(runtime)
    critique.findings[0].evidence[0].text = "```\n# Not a heading\n```"
    text = to_markdown(critique)
    assert "````\n```\n# Not a heading\n```\n````" in text
    assert Critique.model_validate(json.loads(critique.model_dump_json())) == critique


def test_a_parent_agent_can_run_the_critic():
    class Fixer:
        name = "fixer"
        description = "Plans fixes for what Critica finds."

        async def run(self, request, context):
            critique = await Critica().run(request, context.child(limit_usd=2))
            return critique.findings[0].what_to_do

    runtime = ScriptedRuntime(criticize_upkeep=notes(draft("Docs", Category.OPERATIONS)))
    context = RunContext(runtime, Budget(5))
    plan = asyncio.run(Fixer().run(CritiqueRequest(target=str(SAMPLE), record=False), context))
    assert plan == "Change it."
    assert context.budget.spent_usd == pytest.approx(1.0)
    assert max(limit for _, limit in runtime.tasks) <= 2


def test_filters_choose_categories_and_leave_a_trace():
    runtime = ScriptedRuntime(
        criticize_risk_and_cost=notes(
            draft("Worst", level=Level.FIX_NOW),
            draft("Bad"),
            draft("Also bad", confidence="medium"),
            draft("Meh", level=Level.FIX_LATER),
        ),
        challenge=SkepticNotes(
            verdicts=[verdict(1, "stands", Level.FIX_NOW), verdict(2, "stands")]
        ),
    )
    critique = criticize(
        runtime, focus=["security", "tests"], skip=["tests"], min_level="fix_soon", top=2
    )
    names = [task.name for task, _ in runtime.tasks]
    assert [n for n in names if n.startswith("criticize")] == ["criticize risk and cost"]
    criticizing = runtime.tasks[names.index("criticize risk and cost")][0]
    assert "these levels: fix_now, fix_soon." in criticizing.instructions
    assert [f.title for f in critique.findings] == ["Worst", "Bad"]
    assert [(d.title, d.reason) for d in critique.left_out] == [
        ("Also bad", "It is not among the 2 most urgent."),
        ("Meh", "Its level is 'Fix later'."),
    ]
    assert critique.dropped == []
    assert critique.scope == [
        "Categories: Security", "Only level 'Fix soon' or more urgent", "Only the 2 most urgent",
    ]  # fmt: skip
    assert "This is a partial critique" in to_markdown(critique)
    assert "This is a partial critique" in to_html(critique)


def test_filters_that_leave_nothing_are_refused():
    with pytest.raises(ValidationError, match="leave no category"):
        CritiqueRequest(target=".", focus=["tests"], skip=["tests"])


def test_only_findings_about_the_chosen_paths_are_kept():
    runtime = ScriptedRuntime(
        criticize_upkeep=notes(
            draft("In the store", Category.TESTS),
            draft("In the readme", Category.TESTS, path="README.md", kind="observation", text="x"),
        )
    )
    critique = criticize(runtime, paths=["clinic"])
    assert [f.title for f in critique.findings] == ["In the store"]
    assert [d.title for d in critique.left_out] == ["In the readme"]
    # The rest of the project is still there to read.
    assert "README.md" in runtime.tasks[0][0].prompt


def hostile_critique():
    bad = '<script>alert(1)</script> | "x"\n# y'
    runtime = ScriptedRuntime(
        criticize_upkeep=notes(
            draft(bad, Category.TESTS, Level.FIX_NOW),
            draft("Big one", Category.TESTS, effort="large"),
        ),
        combine=TaskFailed("it stopped"),
    )
    return criticize(runtime, objective=bad)


def test_the_summary_table_survives_odd_titles():
    text = to_markdown(hostile_critique())
    rows = [line for line in text.splitlines() if line.startswith("| [")]
    assert len(rows) == 2
    assert '\\| "x" # y | `clinic/store.py:1` | Small |' in rows[0]
    assert text.index("🔴 Fix now") < text.index("🟠 Fix soon")
    assert '<a id="finding-1"></a>' in text


def test_the_page_escapes_what_the_project_says():
    page = to_html(hostile_critique())
    assert "alert(1)" in page
    assert "<script>alert" not in page
    assert page.count("<script>") == 1
    assert 'data-category="tests"' in page


def test_the_terminal_table_fits_the_window():
    critique = hostile_critique()
    critique.findings[1].title = "word " * 60
    lines = to_table(critique, 80).splitlines()
    assert len(lines) == 3
    assert max(map(len, lines)) <= 80
    assert lines[2].endswith("...")


def test_the_run_is_recorded():
    critique = criticize(ScriptedRuntime(), budget=3.0)
    assert (critique.model, critique.budget_usd) == ("scripted", 3.0)
    assert critique.cost_usd == pytest.approx(0.9)
    assert "with scripted." in to_markdown(critique)
    # What it cost is for whoever ran it, not for the readers of the report.
    assert "$" not in to_markdown(critique)


def test_a_critique_goes_on_without_an_overview():
    runtime = ScriptedRuntime(
        understand=TaskFailed("it reached its limit", cost_usd=0.1),
        criticize_upkeep=notes(draft("Untested", Category.TESTS)),
    )
    critique = criticize(runtime, objective="Win")
    assert [f.title for f in critique.findings] == ["Untested"]
    assert critique.understanding.objective == "Win"
    assert "without an overview" in critique.not_examined[0]


def test_a_critic_that_runs_out_of_money_gets_a_short_second_try():
    class Runtime(ScriptedRuntime):
        async def run(self, task, limit_usd):
            quick = "at most five files" in task.instructions
            if task.name == "criticize code" and not quick:
                self.tasks.append((task, limit_usd))
                raise TaskFailed("it reached its share", cost_usd=0.1, out_of_budget=True)
            return await super().run(task, limit_usd)

    runtime = Runtime(cost=0.0, criticize_code=notes(draft("Broken", Category.CORRECTNESS)))
    critique = criticize(runtime, budget=1.0)
    assert [f.title for f in critique.findings] == ["Broken"]
    assert critique.not_examined == [
        "Project structure and Correctness and syntax: only a quick look, "
        "to stay within the budget."
    ]
    second = [limit for task, limit in runtime.tasks if task.name == "criticize code"][1]
    assert second == pytest.approx((1.0 - 0.1 - 0.05) / 2)


def test_a_critic_is_not_tried_again_when_nothing_is_left():
    class Runtime(ScriptedRuntime):
        async def run(self, task, limit_usd):
            if task.name == "criticize code":
                self.tasks.append((task, limit_usd))
                raise TaskFailed("it reached its share", cost_usd=0.97, out_of_budget=True)
            return await super().run(task, limit_usd)

    runtime = Runtime(cost=0.0)
    critique = criticize(runtime, budget=1.0)
    assert critique.not_examined == [
        "Project structure and Correctness and syntax: the spending limit was reached."
    ]
    assert [task.name for task, _ in runtime.tasks].count("criticize code") == 1


def test_another_model_can_judge():
    runtime = ScriptedRuntime(criticize_upkeep=notes(draft("Untested", Category.TESTS)))
    context = RunContext(runtime, Budget(1))
    critique = asyncio.run(
        Critica("other").run(CritiqueRequest(target=str(SAMPLE), record=False), context)
    )
    assert {t.name: t.model for t, _ in runtime.tasks}["challenge"] == "other"
    assert {t.model for t, _ in runtime.tasks if t.name != "challenge"} == {None}
    assert critique.model == "scripted, judged by other"


def test_an_answer_in_the_wrong_form_gets_one_more_try():
    class Runtime(ScriptedRuntime):
        failures = 1

        async def run(self, task, limit_usd):
            if task.name == "understand" and self.failures:
                self.failures -= 1
                self.tasks.append((task, limit_usd))
                raise TaskFailed("it was garbled", cost_usd=0.1, wrong_format=True)
            return await super().run(task, limit_usd)

    runtime = Runtime()
    assert criticize(runtime).not_examined == []
    tries = [limit for task, limit in runtime.tasks if task.name == "understand"]
    assert tries == pytest.approx([0.6, 0.5])

    runtime = Runtime()
    runtime.failures = 2
    assert criticize(runtime).not_examined == [
        "The critics worked without an overview: it was garbled."
    ]


def big_project(folder, files=6, lines=400):
    for n in range(files):
        (folder / f"m{n}.py").write_text("\n".join(f"x{i} = {n}" for i in range(1, lines + 1)))
    (folder / "tests").mkdir()
    (folder / "tests" / "test_m.py").write_text("skip_me = 1")
    (folder / "README.md").write_text("skip_me too")
    return str(folder)


def close_tasks(runtime):
    return [(task, limit) for task, limit in runtime.tasks if task.name.startswith("read ")]


def test_every_source_line_is_put_in_front_of_a_critic(tmp_path):
    target = big_project(tmp_path)
    (tmp_path / "long.py").write_text("\n".join(f"y{i} = 0" for i in range(1, 1201)))
    runtime = ScriptedRuntime(cost=0.0)
    critique = criticize(runtime, target=target)
    tasks = close_tasks(runtime)
    code = "\n".join(t.prompt.split("with line numbers:")[1] for t, _ in tasks)
    assert all(f"\n{i}\ty{i} = 0" in code for i in range(1, 1201))
    assert all(f"\n{i}\tx{i} = {n}" in code for n in range(6) for i in range(1, 401))
    assert "skip_me" not in code
    assert all(task.thorough for task, _ in tasks)
    assert critique.not_examined == []


def test_what_close_reading_finds_is_checked_like_the_rest():
    found = [
        draft("Real", Category.CORRECTNESS),
        draft("Invented", Category.CORRECTNESS, text="not in the file"),
        draft("Not asked for", Category.TESTS),
    ]
    runtime = ScriptedRuntime(read_closely=CloseNotes(traced=[], findings=found))
    critique = criticize(runtime)
    assert [f.title for f in critique.findings] == ["Real"]
    assert [d.title for d in critique.dropped] == ["Invented"]
    assert "challenge" in [task.name for task, _ in runtime.tasks]


def test_code_that_the_budget_does_not_reach_is_named(tmp_path):
    class Runtime(ScriptedRuntime):
        async def run(self, task, limit_usd):
            reply = await super().run(task, limit_usd)
            return Reply(reply.output, 0.0 if task.name == "challenge" else limit_usd)

    reading = READING.model_copy(update={"core_files": ["m5.py"]})
    runtime = Runtime(understand=reading)
    critique = criticize(runtime, budget=1.0, target=big_project(tmp_path))
    tasks = close_tasks(runtime)
    assert "=== m5.py" in tasks[0][0].prompt
    assert sum(limit for _, limit in tasks) <= 0.37
    [gap] = critique.not_examined
    assert gap.startswith("2 of 6 source files were not fully read line by line: m3.py, m4.py.")


def test_code_that_was_not_read_gets_the_money_that_others_left(tmp_path):
    class Runtime(ScriptedRuntime):
        async def run(self, task, limit_usd):
            reply = await super().run(task, limit_usd)
            if task.name != "read closely":
                return Reply(reply.output, 0.01)
            if limit_usd < 0.12:
                raise TaskFailed("the spending limit was reached", limit_usd, out_of_budget=True)
            return Reply(reply.output, 0.12)

    runtime, said = Runtime(), []
    context = RunContext(runtime, Budget(1.0), said.append)
    request = CritiqueRequest(target=big_project(tmp_path, files=3), record=False)
    critique = asyncio.run(Critica().run(request, context))
    assert [task.name for task, _ in close_tasks(runtime)][:6] == ["read closely"] * 6
    assert min(limit for _, limit in close_tasks(runtime)[3:6]) >= 0.12
    assert "Finished 1 of 9 steps." in said
    assert critique.not_examined == []
    assert critique.cost_usd <= 1.0


def test_money_that_close_reading_saves_pays_for_a_second_reading(tmp_path):
    runtime = ScriptedRuntime(cost=0.01)
    critique = criticize(runtime, budget=1.0, target=big_project(tmp_path, files=8))
    tasks = [task for task, _ in close_tasks(runtime)]
    assert ["across functions" in task.instructions for task in tasks] == (
        [False] * 8 + [True] * 8 + [False] * 8
    )
    assert ["taken for granted" in task.instructions for task in tasks] == [False] * 16 + [True] * 8
    assert [task.prompt for task in tasks[:8]] == [task.prompt for task in tasks[8:16]]
    assert critique.not_examined == []


def test_a_second_reading_that_does_not_fit_is_no_gap(tmp_path):
    runtime = ScriptedRuntime(cost=0.05)
    critique = criticize(runtime, budget=1.0, target=big_project(tmp_path))
    assert 6 <= len(close_tasks(runtime)) < 12
    assert critique.not_examined == []


def test_documents_and_other_categories_need_no_close_reading(tmp_path):
    (tmp_path / "plan.md").write_text("# Plan")
    for request in ({"target": str(tmp_path / "plan.md")}, {"focus": [Category.TESTS]}):
        runtime = ScriptedRuntime()
        criticize(runtime, record=False, **request)
        assert not close_tasks(runtime)


def test_parts_are_read_side_by_side_once_their_price_is_known(tmp_path):
    class Runtime(ScriptedRuntime):
        now = most = 0

        async def run(self, task, limit_usd):
            if not task.name.startswith("read "):
                return await super().run(task, limit_usd)
            self.now += 1
            self.most = max(self.most, self.now)
            await asyncio.sleep(0.01)
            self.now -= 1
            return await super().run(task, limit_usd)

    runtime, said = Runtime(cost=0.005), []
    context = RunContext(runtime, Budget(1.0), said.append)
    request = CritiqueRequest(target=big_project(tmp_path, files=10), record=False)
    asyncio.run(Critica().run(request, context))
    assert runtime.most == 6
    assert "Finished 30 of 30 steps." in said


def test_the_code_is_checked_use_by_use(tmp_path):
    def use(what, *files):
        return Use(what=what, promise="It works.", forms=["alone", "twice"], files=list(files))

    listed = [use(f"Do {n}", "m1.py") for n in range(5)]
    listed += [use("Unknown file", "gone.py"), use("Not code", "README.md"), use("Odd", "m2.py")]
    (tmp_path / "huge.py").write_text("z = 1\n" * 1600)
    listed.append(use("Too long", "m3.py", "huge.py"))
    followed = Traced(what="Do 1", case="twice", holds=False)
    lost = draft("Lost", Category.CORRECTNESS, path="m1.py", line=1, text="x1 = 1")
    runtime = ScriptedRuntime(
        cost=0.01,
        understand=READING.model_copy(update={"core_files": ["m0.py"]}),
        list_uses=Uses(uses=listed),
        read_by_use=CloseNotes(traced=[followed], findings=[lost]),
    )
    critique = criticize(runtime, target=big_project(tmp_path))
    prompts = [task.prompt for task, _ in close_tasks(runtime) if task.name == "read by use"]
    assert len(prompts) == 5  # m1.py twice, then m0.py for the unknown file, m2.py and m3.py.
    assert all(f'"Do {n}"' in prompts[0] for n in range(4)) and '"Do 4"' in prompts[1]
    assert "=== m1.py, from line 1 ===\n1\tx1 = 1" in prompts[0]
    assert "=== m0.py" in prompts[2]
    assert "open them: huge.py" in prompts[4] and "z = 1" not in prompts[4]
    assert not any("Not code" in prompt for prompt in prompts)
    assert {f.title for f in critique.findings} == {"Lost"}
    assert critique.followed == [followed] * 5
    assert critique.not_examined == []
    later = [task.prompt for task, _ in close_tasks(runtime) if task.name == "read once more"]
    assert all("already on record" in prompt and "- Lost" in prompt for prompt in later)


def test_uses_that_were_not_reached_are_named(tmp_path):
    listed = [Use(what="Book a visit", promise="It is kept.", forms=[], files=["m1.py"])]
    failed = TaskFailed("it reached its share", cost_usd=0.01, out_of_budget=True)
    runtime = ScriptedRuntime(cost=0.0, list_uses=Uses(uses=listed), read_by_use=failed)
    critique = criticize(runtime, target=big_project(tmp_path))
    assert critique.not_examined == ["Uses that were not checked one by one: Book a visit."]
    assert [task.name for task, _ in runtime.tasks].count("read by use") == 2

    runtime = ScriptedRuntime(list_uses=TaskFailed("it broke", cost_usd=0.01))
    (gap,) = criticize(runtime, target=str(tmp_path)).not_examined
    assert gap == "The code was not checked use by use: it broke."


def test_a_later_look_cuts_long_files_in_other_places(tmp_path):
    (tmp_path / "long.py").write_text("\n".join(f"y{i} = 0" for i in range(1, 1201)))
    with open_source(str(tmp_path)) as source:
        starts = [
            [
                part.code.split("from line ")[1].split()[0]
                for part in parts_of(["long.py"], source, n)
            ]
            for n in (500, 250)
        ]
    assert starts == [["1", "501", "1001"], ["1", "251", "751"]]


def test_later_readings_are_told_which_cases_were_checked(tmp_path):
    (tmp_path / "far.py").write_text("z = 1\n" * 500)
    fine = Traced(what="visit", case="empty name", holds=True)
    runtime = ScriptedRuntime(cost=0.01, read_closely=CloseNotes(traced=[fine], findings=[]))
    criticize(runtime, target=big_project(tmp_path))
    tasks = close_tasks(runtime)
    assert not any("empty name" in t.prompt for t, _ in tasks if t.name == "read closely")
    later = [t.prompt for t, _ in tasks if t.name in ("read again", "read once more")]
    assert later and all(prompt.count("- visit: empty name (judged fine)") == 1 for prompt in later)


def test_money_that_is_left_pays_for_more_rounds_while_they_find_something(tmp_path):
    class Finder(ScriptedRuntime):
        """Finds something new in each of the first `rounds` looks."""

        def __init__(self, rounds, **answers):
            super().__init__(**answers)
            self.left = rounds

        async def run(self, task, limit_usd):
            reply = await super().run(task, limit_usd)
            if task.name != "read once more" or not self.left:
                return reply
            self.left -= 1
            title = f"New {self.left}"
            new = draft(title, Category.CORRECTNESS, path="m0.py", line=1, text="x1 = 0")
            return Reply(CloseNotes(traced=[], findings=[new]), reply.cost_usd)

    project = big_project(tmp_path, files=1)

    def looks(rounds):
        runtime = Finder(rounds, cost=0.001)
        criticize(runtime, target=project, record=False)
        return [task.name for task, _ in runtime.tasks].count("read once more")

    assert looks(0) == 1
    assert looks(1) == 2
    assert looks(9) == 3


def test_findings_that_quote_the_same_lines_get_a_decision_each():
    runtime = ScriptedRuntime(
        criticize_upkeep=notes(
            draft("The cause", Category.TESTS, line=4, text="CREATE TABLE"),
            draft("The effect", Category.TESTS, line=4, text="CREATE TABLE"),
            draft("Another defect", Category.TESTS, line=4, text="CREATE TABLE"),
            draft("Elsewhere", Category.TESTS, line=30, text="LIKE '%{name}%'"),
        ),
        combine=Overlaps(
            pairs=[
                {"findings": [1, 2], "change": "Same", "same_problem": True},
                {"findings": [1, 3], "change": "Two", "same_problem": False},
                # 2 has already joined 1, so 3 does not follow it.
                {"findings": [2, 3], "change": "Same", "same_problem": True},
            ],
            groups=[],
            order=[],
            case_against="",
        ),
    )
    critique = criticize(runtime, focus=["tests"])
    assert len(critique.findings) == 3
    assert [f.includes for f in critique.findings if f.includes] == [["The effect"]]
    prompt = next(task.prompt for task, _ in runtime.tasks if task.name == "combine")
    assert prompt.endswith("Quote the same lines:\n[[1, 2], [1, 3], [2, 3]]")
