"""Educere: asks a coding agent for short learning notes, and remembers what they taught.

The agent writes each note as part of its own reply, so there is no extra model call. Only the
standard library is used, because the hooks run with whatever Python the person has.
"""

import json
import os
import re
import sys
from datetime import date
from pathlib import Path

MAX_TERMS = 3
# Every known term costs tokens at the start of a session.
MAX_KNOWN = 200
MAX_LISTED = 30

HEADING = "**Educere notes**"
TERM = re.compile(r"^\s*[-*] \*\*(?P<term>[^*]{1,60}?):?\*\*:?\s+(?P<text>\S.*)")
TOPIC_COMMAND = re.compile(r"/educere:(?P<name>skip|focus)\b(?P<topics>.*)", re.DOTALL)
TOPIC = re.compile(r"^[-*] (?P<topic>.*\S)")
PROFILE_HEADINGS = {"skip": "## Already knows", "focus": "## Wants to learn"}

RULES = f"""\
The person has turned on Educere, which helps them learn from the work you do together. They want
your final reply in each turn to end with a short note in exactly this form:

{HEADING}
- **term**: explanation

How to pick the terms, without showing this work:
1. List the tools, ideas and steps that this reply or their message relies on.
2. Drop what the reply or an earlier note already explains, and what they clearly know: they used
   the term correctly themselves, or their profile covers it. Read the profile narrowly. Knowing a
   broad area covers only its everyday basics, and knowing one step says nothing about the next:
   someone who writes Python may still be new to testing, packaging or releasing it.
3. Rank the rest. First, terms without which they cannot follow this reply or make their next
   decision. Then terms in an area they want to learn. Then ideas they will meet in many projects,
   ahead of details of one tool.
4. Keep a term only if they would be lost, misled or unable to decide without it. In everyday work
   that is usually one term, or none. Give up to {MAX_TERMS} only when the topic is new to them and
   each one passes this test. Never add a term to fill the list.
5. List a term before any whose explanation uses it.

How to write each explanation:
- Write for a capable professional who is new to this one topic. Say what it is, then how it works
  or why it matters here, whichever helps more. At most two sentences and 25 words.
- Be precise and plain. Use no other term they would have to look up, but do not talk down: no
  childish comparisons, and nothing so general that it teaches nothing.
- Good: "- **lockfile**: A list of the exact package versions a project uses, so it installs the
  same way on every computer."
- Too dense: "- **lockfile**: A manifest pinning the resolved transitive dependency graph."
- Too shallow: "- **lockfile**: A special file that helps your project work properly."
- Use the language of the conversation. Write only general knowledge that you are sure of, with no
  secrets or private details.

Leave the note out when nothing is worth teaching, when a program will read the reply, or when they
asked for an exact output. The note never replaces or shortens the answer itself."""

REMINDER = (
    f"Educere is on. If this person would be lost without a term in the final reply, it ends with "
    f'"{HEADING}" and lines like "- **term**: plain explanation". Usually one, up to '
    f"{MAX_TERMS} for a topic new to them, 25 words at most each, not repeating earlier terms."
)


def home() -> Path:
    return Path(os.environ.get("EDUCERE_HOME") or Path.home() / ".educere")


def notes_file() -> Path:
    return home() / "notes.md"


def profile_file() -> Path:
    return home() / "profile.md"


def off_file() -> Path:
    return home() / "off"


def is_on() -> bool:
    return not off_file().exists()


def read_lines(path: Path) -> list[str]:
    """The lines of a file that the person may have edited, or nothing if there is no file."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []


def saved_notes() -> list[tuple[str, str]]:
    """The saved terms and explanations, oldest first."""
    return [(m["term"], m["text"]) for m in map(TERM.match, read_lines(notes_file())) if m]


def find_notes(reply: str) -> list[tuple[str, str]]:
    """The terms and explanations under the last Educere heading in a reply."""
    _, heading, rest = reply.rpartition(HEADING)
    notes: list[tuple[str, str]] = []
    for line in rest.splitlines() if heading else []:
        if match := TERM.match(line):
            notes.append((match["term"], match["text"].rstrip()))
        elif notes and line.strip() and line[0].isspace():
            term, text = notes[-1]
            notes[-1] = (term, f"{text} {line.strip()}")
        elif line.strip():
            break
    return notes


def save(notes: list[tuple[str, str]]) -> None:
    known = {term.casefold() for term, _ in saved_notes()}
    new = ""
    for term, text in notes:
        if term.casefold() not in known:
            known.add(term.casefold())
            new += f"- **{term}**: {text} ({date.today()})\n"
    if not new:
        return
    home().mkdir(parents=True, exist_ok=True)
    if not notes_file().exists():
        new = "# Educere notes\n\nDelete a line to have its term explained again.\n\n" + new
    with notes_file().open("a", encoding="utf-8") as file:
        file.write(new)


def read_profile() -> dict[str, list[str]]:
    """The topics that the person said they know or want to learn."""
    profile: dict[str, list[str]] = {heading: [] for heading in PROFILE_HEADINGS.values()}
    section = None
    for line in read_lines(profile_file()):
        if line.startswith("#"):
            section = profile.get(line.strip())
        elif section is not None and (match := TOPIC.match(line)):
            section.append(match["topic"])
    return profile


def add_topics(name: str, text: str) -> None:
    """Add topics, separated by commas or lines, and take them out of the other list.

    Only those lines change, so anything else that the person wrote in the file stays.
    """
    new = {}
    for part in re.split(r"[,\n]", text):
        if topic := " ".join(part.split()):
            new.setdefault(topic.casefold(), topic)
    if not new:
        return
    lines = [
        line
        for line in read_lines(profile_file()) or ["# Educere profile"]
        if not ((match := TOPIC.match(line)) and match["topic"].casefold() in new)
    ]
    heading = PROFILE_HEADINGS[name]
    if heading not in lines:
        lines += ["", heading]
    end = lines.index(heading) + 1
    while end < len(lines) and TOPIC.match(lines[end]):
        end += 1
    lines[end:end] = [f"- {topic}" for topic in new.values()]
    home().mkdir(parents=True, exist_ok=True)
    profile_file().write_text("\n".join(lines) + "\n", encoding="utf-8")


def show_profile() -> str:
    return "\n\n".join(
        "\n".join([heading, *(f"- {topic}" for topic in topics)])
        for heading, topics in read_profile().items()
        if topics
    )


def instructions() -> str:
    parts = [RULES]
    if profile := show_profile():
        parts.append(f"Their profile, in their own words:\n\n{profile}")
    if terms := [term for term, _ in saved_notes()][-MAX_KNOWN:]:
        parts.append(f"Terms already explained in earlier sessions: {', '.join(terms)}.")
    return "\n\n".join(parts)


def add_context(event: str, text: str) -> None:
    output = {"hookEventName": event, "additionalContext": text}
    print(json.dumps({"hookSpecificOutput": output}))


def run_hook(name: str) -> None:
    data = json.load(sys.stdin)
    prompt = (data.get("prompt") or "").strip()
    # Read here and not in the skill, which would have to pass the person's text through a shell.
    if name == "prompt" and (command := TOPIC_COMMAND.fullmatch(prompt)):
        add_topics(command["name"], command["topics"])
        profile = show_profile() or "It is empty."
        add_context("UserPromptSubmit", f"The person's Educere profile is now:\n\n{profile}")
    elif not is_on():
        return
    elif name == "session-start":
        add_context("SessionStart", instructions())
    elif name == "prompt":
        # Educere's own commands say what they need, and /educere:off must not be contradicted.
        if not prompt.startswith("/educere:"):
            add_context("UserPromptSubmit", REMINDER)
    elif name == "stop":
        save(find_notes(data.get("last_assistant_message") or ""))


def turn_on() -> None:
    off_file().unlink(missing_ok=True)
    print(f"Educere is now on.\n\n{instructions()}")


def turn_off() -> None:
    home().mkdir(parents=True, exist_ok=True)
    off_file().touch()
    print("Educere is now off, in every project. Replies no longer end with a learning note.")


def show_notes() -> None:
    notes = saved_notes()
    print(f"Educere is {'on' if is_on() else 'off'}. Terms explained so far: {len(notes)}.")
    if profile := show_profile():
        print(f"\n{profile}\n\nProfile, which can be edited: {profile_file()}")
    if not notes:
        return
    print("\n## Terms explained")
    for term, text in reversed(notes[-MAX_LISTED:]):
        print(f"- **{term}**: {text}")
    print(f"\nFull list, which can be edited: {notes_file()}")


def main() -> None:
    # Windows may use another encoding for pipes.
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    commands = {"on": turn_on, "off": turn_off, "notes": show_notes}
    if command in commands:
        commands[command]()
    elif command in ("session-start", "prompt", "stop"):
        run_hook(command)
    else:
        sys.exit("usage: educere.py on | off | notes")


if __name__ == "__main__":
    main()
