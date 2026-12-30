# Agents basket

A collection of agents, each solving a different problem. Some work alone. Others can call each
other as parent and child.

| Agent | What it does |
| --- | --- |
| [Critica](src/agents_basket/agents/critica) | Criticizes a software project or design and ranks what to improve first |

## Set up

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/) and an Anthropic API key from the
[Claude Console](https://platform.claude.com/). Runs are billed to that key.

    uv sync
    export ANTHROPIC_API_KEY=...

## Critica

A reviewer asks whether work is acceptable. Critica is a critic: it assumes the work can be better
and looks for the strongest honest case against it, starting with whether it achieves its objective.

    uv run critica path/to/project
    uv run critica https://github.com/owner/repo --stage production
    uv run critica design.md --objective "Cut missed appointments by half" \
        --constraints "Two developers, six weeks"

It prints a short table and writes three files to `critica-report`:

- `critique.html` for reading in a browser, with filters by urgency, category, effort and text
- `critique.md` for reading as text or pasting into an issue
- `critique.json` for programs

| Option | Use |
| --- | --- |
| `--objective` | What the project is meant to achieve. Without it, Critica infers one and says so |
| `--constraints` | Anything that limits what is sensible, such as team size or expected load |
| `--stage` | `prototype`, `growing` or `production` |
| `--strictness` | `lenient`, `strict` (default) or `ruthless` |
| `--budget` | Stop near this many US dollars. The default is 1. It is an estimate, not a hard limit |
| `--model` | A Claude model. The default is `claude-haiku-5-5`, which is the cheapest |
| `--judge-model` | Another model to test the findings, since it has other blind spots than the first |
| `--out` | Where to write the reports |
| `--dry-run` | List what Critica would look at, without using a model |

Each finding has one of four tags:

| Tag | Meaning |
| --- | --- |
| Fix now | Breaks the goal, loses data or exposes users |
| Fix soon | Will cause failures or block growth |
| Fix later | Costs time or clarity, but is not dangerous |
| Optional | A better way worth weighing. Fine to leave as it is |

### Filters

All are optional and can be combined. A filtered report says so at the top, and lists what the
filters left out.

| Filter | Use |
| --- | --- |
| `--focus` | Only these categories, such as `tests,security`. Uses fewer model calls |
| `--skip` | All categories except these |
| `--path` | Only findings about a file, folder or pattern, such as `src/api` or `'*.sql'`. Can be repeated |
| `--since` | Only findings about files changed since a git branch, tag or commit, such as `main` |
| `--min-level` | Leave out anything less urgent than `fix-now`, `fix-soon`, `fix-later` or `optional` |
| `--top` | Only this many findings, the most urgent ones |

The categories are `objective`, `architecture`, `structure`, `correctness`, `security`,
`efficiency`, `tests` and `operations`. With `--path` and `--since`, Critica can still read the
rest of the project for context.

    uv run critica . --focus tests                   # what is not tested, and should be
    uv run critica . --since main --min-level fix-soon   # before you merge a branch

### Its memory

In a local project, Critica keeps a record that grows with every critique. `CRITICA.md` is for
people: the versions so far, what is open, what you accepted and what was fixed. `.critica` holds
the same for the next run. Commit both, so that the record travels with the code. Use `--no-record`
to leave the project untouched.

- **Findings keep their number.** Each run checks the earlier ones again and looks for new ones.
- **Nothing closes without proof.** A finding counts as fixed only if its quoted code is gone, or if
  a quote from the project shows the fix. If removed code comes back, the finding reopens.
- **Your reasons are tested.** To live with a finding, say why:

      uv run critica accept 4 --because "Only one clinic uses this" --project path/to/project

  The choice is yours, so Critica does not argue with it. Later runs only check whether the reason is
  still true. If the project shows that it is not, the finding comes back and says so.
- **Urgency follows the project.** Give the `--stage` and levels are judged again for it, so what was
  optional in a prototype can become "fix now" in production.

The record is meant to last as long as the project. It stays short: `CRITICA.md` shows the last five
versions and the ten latest fixes, and fixed findings are forgotten after ten more versions. After a
rewrite, a new goal or a change of owner, run `critica restart`. It puts the old record away in
`.critica` and begins again at version 1.

### Use it from another agent

`critica-mcp` offers Critica over the [Model Context Protocol](https://modelcontextprotocol.io),
which Claude Code, Cursor, Codex and most agent frameworks can use. For Claude Code, run this in
the project you want criticized, with the path to your copy of this repository:

    claude mcp add --env ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY --transport stdio critica \
        -- uv run --project /path/to/agents-basket critica-mcp

This saves your key in Claude Code's settings on your computer. Then ask Claude Code something like
"use critica on this project, only the tests".

Other clients take the same command, usually as JSON. Name the folder it may read with `--root`:

    {
      "mcpServers": {
        "critica": {
          "command": "uv",
          "args": ["run", "--project", "/path/to/agents-basket", "critica-mcp",
                   "--root", "/path/to/project"],
          "env": {"ANTHROPIC_API_KEY": "..."}
        }
      }
    }

The agent gets three tools. `start_critique` takes the same options and filters as the command,
`get_critique` waits up to 40 seconds at a time for the result, and `stop_critique` ends a run. You
decide what the agent cannot change:

| Option | Use |
| --- | --- |
| `--root` | The only local folder it may read. The default is the open project |
| `--model` | The default is `claude-haiku-5-5` |
| `--budget` | Stop each critique near this many US dollars. The default is 1 |
| `--judge-model` | Another model to test the findings |
| `--no-record` | Do not keep `CRITICA.md` in the project |
| `--total-budget` | Refuse new critiques after spending this much. The default is 3, until a restart |

### How it works

1. **Map.** Copies the readable files to a temporary folder and lists them. No model is used.
2. **Understand.** Writes down the objective, the design and the assumptions.
3. **Criticize.** Two kinds of critic work in parallel. Four specialists look at the whole project,
   each on two of the eight categories. Close readers are given the source code itself, about 500
   lines at a time, and follow every function through the case most likely to break it. If there is
   money left, they read it again, this time following outside input and open resources. If there is
   a record, another task checks the earlier findings again. A specialist that runs out of money gets
   a short second try, and the report names any source file that was not fully read.
4. **Challenge.** A skeptic goes back to the source and tries to disprove each finding. It can lower
   its urgency or confidence, but never raise them.
5. **Combine.** Joins findings that one change would resolve, compares all of them to decide what to
   fix first, and gives a verdict.
6. **Rank.** Sorts by level, from "fix now" to "optional", and by that comparison within a level.

Before step 4, code checks that every quote really is in the project and corrects its line number.
A finding whose quotes are all missing is dropped. The report names anything that could not be
examined, and `critique.json` lists the findings that were rejected or left out, with reasons.

### Safety

- The model can read, but it cannot change files or run commands. Only `CRITICA.md` and `.critica`
  are written in the project, by ordinary code.
- It reads a copy that leaves out files ignored by git, links, and files whose names suggest
  secrets, such as `.env`. The names of the withheld files are shown to it, but not the content.
- It ignores agent settings inside the project, such as `.claude`.
- The files it reads are sent to Anthropic's API.

Keys with a well-known shape, such as those of AWS, GitHub or Stripe, are also removed from the
content of the copy. Other secrets written directly in source code are not recognized, and would be
sent.

### Measure it

`evals/critica/sample_project` is a small project with seven planted flaws and two decoys.

    uv run critica evals/critica/sample_project --no-record
    uv run python evals/critica/score.py critica-report/critique.json

Runs in December 2026, one each:

| Model | Cost | Planted flaws caught |
| --- | --- | --- |
| `claude-haiku-5-5`, latest | $0.03 | 6 of 7, no false alarms |
| `claude-haiku-5-5`, first version | $0.04 | 7 of 7 |
| `claude-sonnet-5-6`, first version | $0.46 | 6 of 7 |

The latest run saw the slow query that it missed only as unused code, which it also is. Sonnet
explained consequences in more depth and ran before the combining step existed. The first Haiku
run made one wrong claim, about database locks. The sample is tiny, so expect larger projects to cost more
and to be harder. For an important decision, use `--model claude-sonnet-5-6 --budget 3`.

On a real project of about 7,800 lines, `claude-opus-5-6` cost $3.93 and raised 22 findings. The
first four were tried in a browser or a test, and all four were real.

A fairer test is an old version of a real library, with bugs that its authors fixed later. Haiku ran
once on each of two:

| Size | Cost | Known bugs caught | Findings | Shown to be wrong |
| --- | --- | --- | --- | --- |
| About 2,900 lines | $0.21 | 9 of 24 | 30 | 3 |
| About 4,200 lines | $0.33 | 9 of 32 | 35 | 2 |

In the second one, the authors also fixed 11 other problems that Critica raised. Not every finding
could be tested. It still misses most bugs, so use it alongside tests and a human review, not instead.

## Add an agent

An agent has a `name`, a `description` and a `run` method that takes a typed request and a
`RunContext`, and returns a typed result. Put it in its own package under
`src/agents_basket/agents`.

A parent agent runs a child by calling the same method with part of its own budget:

    critique = await Critica().run(CritiqueRequest(target="."), context.child(limit_usd=2))

Agents never import an agent framework. They pass a `ModelTask` to the context, and
`core/claude_runtime.py` carries it out with the Claude Agent SDK. Moving to another framework, such
as LangChain Deep Agents, means writing one more class with the same `run` method.

## Develop

    uv run pytest
    uv run ruff check . && uv run ruff format --check .

The tests need no API key. Changes reach `main` through a pull request, once these checks pass.

## License

[MIT](LICENSE)
