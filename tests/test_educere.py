import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "plugins/educere/educere.py"
REPLY = """It is installed.

**Educere notes**
- **uv**: Installs Python packages.
- **PyPI:** The public store for Python packages.
"""


@pytest.fixture
def educere(tmp_path):
    def run(command, **data):
        done = subprocess.run(
            [sys.executable, SCRIPT, command],
            input=json.dumps(data),
            env={**os.environ, "EDUCERE_HOME": str(tmp_path / "home")},
            capture_output=True,
            encoding="utf-8",
            check=True,
        )
        return done.stdout

    return run


def context(output):
    return json.loads(output)["hookSpecificOutput"]["additionalContext"]


def test_taught_terms_are_remembered_once(educere):
    assert "already explained in earlier sessions" not in context(educere("session-start"))
    educere("stop", last_assistant_message=REPLY)
    educere("stop", last_assistant_message=REPLY.replace("**uv**", "**UV**"))
    assert context(educere("session-start")).endswith("earlier sessions: uv, PyPI.")
    listed = educere("notes")
    assert "so far: 2." in listed
    assert "- **PyPI**: The public store" in listed


@pytest.mark.parametrize("reply", [None, "Done.", "- **uv**: A bullet with no heading."])
def test_a_reply_without_a_note_saves_nothing(educere, reply):
    educere("stop", last_assistant_message=reply)
    assert "so far: 0." in educere("notes")


def test_a_note_is_found_when_it_wraps_or_does_not_end_the_reply(educere):
    wrapped = REPLY.replace("Python packages.\n", "Python\n  packages.\n", 1)
    educere("stop", last_assistant_message=f"{wrapped}\nShall I go on?\n- **No**: not a term")
    listed = educere("notes")
    assert "so far: 2." in listed
    assert "- **uv**: Installs Python packages." in listed


def test_off_silences_everything_until_on(educere):
    assert "Educere notes" in context(educere("prompt", prompt="hello"))
    educere("off")
    assert educere("session-start") == educere("prompt", prompt="hello") == ""
    educere("stop", last_assistant_message=REPLY)
    assert "is off. Terms explained so far: 0." in educere("notes")
    assert "Educere notes" in educere("on")
    assert educere("prompt", prompt="hello")


def test_own_commands_get_no_reminder(educere):
    assert educere("prompt", prompt="/educere:off") == ""


def test_profile_keeps_the_persons_words_and_one_list_per_topic(educere):
    educere("prompt", prompt="/educere:skip writing Python, it's basics\ngit `rm` $(x)")
    educere("off")
    shown = context(educere("prompt", prompt="/educere:focus Writing python, testing"))
    educere("on")
    expected = (
        "## Already knows\n- it's basics\n- git `rm` $(x)\n\n"
        "## Wants to learn\n- Writing python\n- testing"
    )
    assert shown.endswith(expected)
    assert expected in context(educere("session-start"))
    assert expected in educere("notes")


def test_profile_command_without_topics_changes_nothing(educere):
    assert context(educere("prompt", prompt="/educere:skip")).endswith("It is empty.")
    assert "profile" not in educere("notes").lower()


def test_what_the_person_wrote_in_the_profile_stays(educere, tmp_path):
    profile = tmp_path / "home" / "profile.md"
    profile.parent.mkdir()
    profile.write_bytes(b"## Already knows\n* Docker\n- git\n\nMy own caf\xe9 remark\n")
    educere("prompt", prompt="/educere:skip SQL, sql")
    educere("prompt", prompt="/educere:focus docker")
    text = profile.read_text(encoding="utf-8")
    assert text.startswith("## Already knows\n- git\n- SQL\n\nMy own caf")
    assert text.endswith("remark\n\n## Wants to learn\n- docker\n")
