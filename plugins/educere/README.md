# Educere

Learn from your coding agent while it works. When a reply uses terms you may not know, Educere has
the agent explain up to three of them at the end:

> **Educere notes**
> - **PyPI**: The public registry that Python packages are installed from. Publishing there lets
>   anyone install your tool by name.
> - **lockfile**: A list of the exact package versions a project uses, so it installs the same way
>   on every computer.

- Terms you need to follow the reply or make your next decision come first, then what you said you
  want to learn. Expect one term in everyday work, up to three on a new topic, and no note when
  nothing is worth teaching.
- Each term is meant to be explained once. Educere remembers it across projects and sessions.

*Educere* is Latin for "to lead out", and is often linked to the word *educate*.

## Install

You need [Claude Code](https://code.claude.com/docs) and Python 3.9 or later, which must run as
`python3`. In Claude Code, run these one at a time:

    /plugin marketplace add sheesh-meeta/agents-basket
    /plugin install educere@agents-basket

Then start a new session. Notes are on from the start.

| Command | Use |
| --- | --- |
| `/educere:off` | Stop the notes, in every project |
| `/educere:on` | Start them again |
| `/educere:skip` | Name what you already know, such as `/educere:skip writing Python code, git basics` |
| `/educere:focus` | Name what you want to learn, such as `/educere:focus testing, releasing packages` |
| `/educere:notes` | Show your profile and the terms explained so far |

Topics can be broad or specific, and Educere reads them narrowly. If you say you know how to write
Python code, it can still explain testing or packaging.

## How it works

1. When a session starts, Educere tells the agent how to pick and write a note, what you know or want
   to learn, and which terms you have seen.
2. With each message, it adds a one-line reminder.
3. After each reply, it saves the new terms.

The agent writes the note as part of its own reply, so there is no API key and no second model call.
The instructions and the notes use a few more tokens.

### Your data

Everything is saved in `~/.educere` on your computer, and you can edit it:

- `notes.md` has the terms explained so far. Delete a line to have its term explained again.
- `profile.md` has what you know and want to learn.

Educere sends nothing anywhere itself. Your topics and the names of the terms do become part of what
your agent's model reads. To remove everything, uninstall the plugin and delete the folder.

## Limits

- The agent chooses the terms, so it can skip a note, repeat a term or be wrong. Check anything
  important.
- It is made for software work, in Claude Code only for now.
- Browser sessions start on a new computer each time, so your profile and terms are forgotten there.
