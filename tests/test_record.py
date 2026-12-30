import json
import shutil

import pytest
from test_critica import SAMPLE, ScriptedRuntime, criticize, draft, notes

from agents_basket.agents.critica import Category, Level, cli
from agents_basket.agents.critica.models import Overlaps, Rechecks
from agents_basket.agents.critica.page import to_html
from agents_basket.agents.critica.record import State, accept, open_record, restart
from agents_basket.agents.critica.report import to_markdown
from agents_basket.agents.critica.source import SourceError, open_source
from agents_basket.core import TaskFailed

SEARCH = {"line": 37, "text": "LIKE '%{name}%'"}


@pytest.fixture
def project(tmp_path):
    return shutil.copytree(SAMPLE, tmp_path / "project")


def run(project, *found, answers=(), **more):
    settings = {k: more.pop(k) for k in ("stage", "focus", "paths", "min_level") if k in more}
    runtime = ScriptedRuntime(
        criticize_risk_and_cost=notes(*found), recheck=Rechecks(answers=list(answers)), **more
    )
    critique = criticize(runtime, target=str(project), record=True, **settings)
    return critique, runtime


def answer(number, result, level=Level.FIX_SOON, *quotes, note="Seen."):
    evidence = [{"kind": "quote", "path": path, "line": 1, "text": text} for path, text in quotes]
    return dict(finding=number, result=result, level=level, evidence=evidence, note=note)


def edit(project, old, new, file="clinic/store.py"):
    text = (project / file).read_text()
    assert old in text
    (project / file).write_text(text.replace(old, new))


def states(project):
    return {issue.number: issue.state.value for issue in open_record(project).issues}


def test_findings_keep_their_numbers_from_version_to_version(project):
    first, _ = run(project, draft("Injection", level=Level.FIX_NOW, **SEARCH), draft("Imports"))
    assert [(f.number, f.title) for f in first.findings] == [(1, "Injection"), (2, "Imports")]

    edit(project, SEARCH["text"], "LIKE ?")
    second, runtime = run(
        project,
        draft("Worse", level=Level.FIX_NOW, line=5, text="CREATE TABLE"),
        answers=[answer(1, "fixed", note="It uses a parameter."), answer(2, "still_there")],
    )
    assert [(f.number, f.since) for f in second.findings] == [(3, 2), (2, 1)]
    assert [(item.number, item.note) for item in second.fixed] == [(1, "It uses a parameter.")]
    prompts = {task.name: task.prompt for task, _ in runtime.tasks}
    assert "already on record" in prompts["criticize risk and cost"]
    assert "- Imports" in prompts["criticize risk and cost"]

    text = to_markdown(second)
    assert "Since version 1: 1 fixed, 1 still open, 1 new." in text
    assert "Since version 1: 1 fixed" in to_html(second)
    page = (project / "CRITICA.md").read_text()
    assert page.index("## Open (2)") < page.index("## Fixed lately")
    assert "| 1 | Injection | 2 | It uses a parameter. |" in page


@pytest.mark.parametrize(
    ("quote", "state"),
    [
        (None, State.OPEN),
        (("clinic/store.py", "this is not in the file"), State.OPEN),
        (("clinic/app.py", "import"), State.FIXED),
    ],
)
def test_nothing_is_closed_without_proof(project, quote, state):
    run(project, draft("Imports"))
    quotes = [quote] if quote else []
    critique, _ = run(project, answers=[answer(1, "fixed", Level.FIX_SOON, *quotes)])
    assert states(project) == {1: state}
    if state is State.OPEN:
        assert critique.findings[0].note == "It may be fixed, but no code shows it."


def test_a_reason_is_tested_again_and_fails_only_with_proof(project):
    run(project, draft("One database"))
    accept(project, 1, "Only one\nclinic uses it.")
    assert "| 1 | One database | Only one clinic uses it. |" in (project / "CRITICA.md").read_text()

    held, runtime = run(project, answers=[answer(1, "reason_holds")])
    asked = next(task for task, _ in runtime.tasks if task.name == "recheck")
    assert '"accepted_because": "Only one clinic uses it."' in asked.prompt
    assert held.findings == []
    assert [item.note for item in held.accepted] == ["Only one clinic uses it."]

    proof = ("clinic/app.py", "import")
    run(project, answers=[answer(1, "reason_fails", note="There are more now.")])
    assert states(project) == {1: State.ACCEPTED}
    # That the problem is serious does not overrule the author.
    run(project, answers=[answer(1, "still_there", Level.FIX_NOW, proof)])
    assert states(project) == {1: State.ACCEPTED}

    broken, _ = run(
        project, answers=[answer(1, "reason_fails", Level.FIX_NOW, proof, note="Two clinics now.")]
    )
    assert broken.findings[0].note == (
        'You accepted this because "Only one clinic uses it.". Two clinics now.'
    )
    assert broken.findings[0].was is Level.FIX_SOON
    assert broken.accepted == []


def test_removed_code_that_returns_is_noticed_without_a_model(project):
    run(project, draft("Injection", **SEARCH))
    edit(project, SEARCH["text"], "LIKE ?")
    run(project, answers=[answer(1, "fixed")])
    assert states(project) == {1: State.FIXED}
    edit(project, "LIKE ?", SEARCH["text"])
    critique, runtime = run(project)
    assert "It came back" in critique.findings[0].note
    assert "recheck" not in [task.name for task, _ in runtime.tasks]


def test_levels_follow_the_stage(project):
    run(project, draft("No backups", level=Level.OPTIONAL), stage="prototype")
    critique, runtime = run(
        project, answers=[answer(1, "still_there", Level.FIX_NOW)], stage="production"
    )
    assert "was optional" in to_markdown(critique)
    assert "in production" in next(t.prompt for t, _ in runtime.tasks if t.name == "recheck")
    page = (project / "CRITICA.md").read_text()
    assert "Version 1: optional, open." in page
    assert "Version 2: fix now, open." in page


def test_filters_leave_the_rest_of_the_record_alone(project):
    run(project, draft("Slow", Category.EFFICIENCY), draft("Open door"))
    critique, runtime = run(project, focus=["tests"])
    assert critique.findings == []
    assert "recheck" not in [task.name for task, _ in runtime.tasks]
    assert states(project) == {1: State.OPEN, 2: State.OPEN}
    # A finding that a filter hides is still remembered.
    run(project, draft("Minor", level=Level.OPTIONAL), min_level="fix_now")
    assert len(states(project)) == 3


def test_a_known_finding_absorbs_a_repeat(project):
    run(project, draft("Known"), draft("Also known"))
    critique, _ = run(
        project,
        draft("Known in other words", level=Level.FIX_NOW, line=5, text="CREATE TABLE"),
        answers=[answer(1, "still_there"), answer(2, "still_there")],
        combine=Overlaps(
            groups=[{"findings": [1, 2]}, {"findings": [1, 3]}],
            order=[2, 1, 3],
            case_against="It leaks.",
        ),
    )
    absorbed = next(f for f in critique.findings if f.includes)
    assert (absorbed.level, absorbed.was) == (Level.FIX_NOW, Level.FIX_SOON)
    assert len(states(project)) == 2
    page = (project / "CRITICA.md").read_text()
    assert page.index("| 1 | ") < page.index("| 2 | \U0001f7e0")
    assert "> It leaks." in (project / "CRITICA.md").read_text()


def test_a_failed_recheck_keeps_findings_open(project):
    run(project, draft("Known"))
    runtime = ScriptedRuntime(recheck=TaskFailed("it stopped"))
    critique = criticize(runtime, target=str(project), record=True)
    assert [(f.number, f.challenged) for f in critique.findings] == [(1, False)]
    assert "1 finding from before not checked again: it stopped." in critique.not_examined


def test_the_record_is_not_shown_to_the_critics(project):
    run(project, draft("Known"))
    with open_source(str(project)) as source:
        assert not [path for path in source.map.files if "critica" in path.lower()]


def test_someone_elses_file_is_not_replaced(project):
    (project / "CRITICA.md").write_text("My notes")
    with pytest.raises(SourceError, match="was not written by Critica"):
        run(project)
    assert (project / "CRITICA.md").read_text() == "My notes"


def test_links_in_the_project_lead_nowhere(project, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("<!-- Written by Critica. Changes made here are overwritten. -->")
    before = outside.read_text()
    (project / "CRITICA.md").symlink_to(outside)
    run(project)
    assert outside.read_text() == before
    shutil.rmtree(project / ".critica")
    (project / ".critica").symlink_to(tmp_path)
    with pytest.raises(SourceError, match="cannot keep its record"):
        run(project)


def test_a_damaged_record_is_reported_before_paying(project):
    (project / ".critica").mkdir()
    (project / ".critica" / "record.json").write_text("{")
    with pytest.raises(SourceError, match="cannot be read"):
        run(project)


def test_accepting_from_the_terminal(project, capsys):
    run(project, draft("Known"))
    known = ["--project", str(project)]
    assert cli.main(["accept", "1", "--because", "It is a demo.", *known]) == 0
    assert "Accepted 1. Known" in capsys.readouterr().out
    assert cli.main(["accept", "9", "--because", "x", *known]) == 1
    assert "no finding 9" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["accept", "1", "--because", " ", *known])
    record = json.loads((project / ".critica" / "record.json").read_text())
    assert record["issues"][0]["reason"] == "It is a demo."


def test_the_record_stays_small_over_a_long_life(project):
    run(project, draft("First", **SEARCH))
    edit(project, SEARCH["text"], "LIKE ?")
    run(project, answers=[answer(1, "fixed")])
    for number in range(2, 13):
        found = draft(f"Problem {number}", level=Level.OPTIONAL)
        run(project, found, answers=[answer(number - 1, "still_there")] if number > 2 else [])
    record = open_record(project)
    assert len(record.versions) == 13
    # The first finding was fixed long ago, and its number is not used again.
    assert 1 not in states(project) and record.last_number == 12
    page = (project / "CRITICA.md").read_text()
    assert "8 earlier versions are in `.critica`." in page


def test_starting_again_keeps_the_old_record(project, capsys):
    assert restart(project) is None
    for _ in range(2):
        run(project, draft("Known"))
        assert cli.main(["restart", "--project", str(project)]) == 0
        assert "The old record is in" in capsys.readouterr().out
        assert not (project / "CRITICA.md").exists()
    assert len(list((project / ".critica").glob("record-until-*.json"))) == 2
    again, _ = run(project, draft("Known"))
    assert (again.version, again.findings[0].number) == (1, 1)
