import argparse

import pytest

from agents_basket.agents.critica import Category, cli
from agents_basket.core import TaskFailed


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("tests", [Category.TESTS]),
        ("sec, eff", [Category.SECURITY, Category.EFFICIENCY]),
        ("design", [Category.ARCHITECTURE]),
        ("correctness_and_syntax", [Category.CORRECTNESS]),
        ("Project structure", [Category.STRUCTURE]),
    ],
)
def test_categories_have_short_names(text, expected):
    assert cli._categories(text) == expected


@pytest.mark.parametrize("text", ["speed", "s", "tests,", ""])
def test_unclear_categories_are_refused(text):
    with pytest.raises(argparse.ArgumentTypeError, match="is not one of"):
        cli._categories(text)


def test_every_listed_short_name_works():
    assert cli._categories(cli.SHORT_NAMES) == list(Category)


def test_the_target_may_follow_a_filter(tmp_path, capsys):
    (tmp_path / "a.py").write_text("x = 1")
    (tmp_path / "b.py").write_text("x = 1")
    arguments = ["--focus", "tests", str(tmp_path), "--path", "a.py", "--dry-run"]
    assert cli.main(arguments) == 0
    assert "Only findings about these files are wanted" in capsys.readouterr().out


def test_an_unusable_report_folder_is_noticed_before_paying(tmp_path, capsys, monkeypatch):
    (tmp_path / "a.md").write_text("text")
    monkeypatch.setattr(cli, "ClaudeRuntime", lambda **_: pytest.fail("a model was used"))
    out = tmp_path / "a.md" / "report"
    assert cli.main([str(tmp_path / "a.md"), "--out", str(out)]) == 1
    assert "critica:" in capsys.readouterr().err


def test_a_failed_run_says_what_it_cost(tmp_path, capsys, monkeypatch):
    class Failing:
        model = "failing"

        def __init__(self, model):
            pass

        async def run(self, task, limit_usd):
            raise TaskFailed("it broke", cost_usd=0.25)

    (tmp_path / "a.md").write_text("text")
    monkeypatch.setattr(cli, "ClaudeRuntime", Failing)
    assert cli.main([str(tmp_path / "a.md"), "--out", str(tmp_path / "out")]) == 1
    message = capsys.readouterr().err
    assert "Using claude-haiku-5-5. Stops near $1.00." in message
    assert "it broke" in message and "\nAbout $1.00 was spent." in message
