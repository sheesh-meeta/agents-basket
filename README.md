# Agents basket

A collection of agents, each solving a different problem. Some work alone. Others can call each
other as parent and child.

| Agent | What it does |
| --- | --- |
| [Critic](src/agents_basket/agents/critic) | Criticizes a software project or design and ranks what to improve first |

## Set up

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/) and an Anthropic API key from the
[Claude Console](https://platform.claude.com/). Runs are billed to that key.

    uv sync
    export ANTHROPIC_API_KEY=...

## Critic

A reviewer asks whether work is acceptable. The critic assumes it can be better and looks for the
strongest honest case against it, starting with whether it achieves its objective.

    uv run critic path/to/project
    uv run critic https://github.com/owner/repo --stage production
    uv run critic design.md --objective "Cut missed appointments by half" \
        --constraints "Two developers, six weeks"

It prints a short table and writes three files to `critic-report`:

- `critique.html` for reading in a browser, with filters by level, category, effort and text
- `critique.md` for reading as text or pasting into an issue
- `critique.json` for programs

| Option | Use |
| --- | --- |
| `--objective` | What the project is meant to achieve. Without it, the critic infers one and says so |
| `--constraints` | Anything that limits what is sensible, such as team size or expected load |
| `--stage` | `prototype`, `growing` or `production` |
| `--strictness` | `lenient`, `strict` (default) or `ruthless` |
| `--budget` | Stop near this many US dollars. The default is 1. It is an estimate, not a hard limit |
| `--model` | A Claude model. The default is `claude-haiku-5-5`, which is the cheapest |
| `--out` | Where to write the reports |
| `--dry-run` | List what the critic would look at, without using a model |

### Filters

All are optional and can be combined. A filtered report says so at the top, and lists what the
filters left out.

| Filter | Use |
| --- | --- |
| `--focus` | Only these categories, such as `tests,security`. Uses fewer model calls |
| `--skip` | All categories except these |
| `--path` | Only findings about a file, folder or pattern, such as `src/api` or `'*.sql'`. Can be repeated |
| `--since` | Only findings about files changed since a git branch, tag or commit, such as `main` |
| `--min-level` | Leave out anything less urgent than `fix-now`, `fix-soon`, `improve` or `consider` |
| `--top` | Only this many findings, the most urgent ones |

The categories are `objective`, `architecture`, `structure`, `correctness`, `security`,
`efficiency`, `tests` and `operations`. With `--path` and `--since`, the critic can still read the
rest of the project for context.

    uv run critic . --focus tests                   # what is not tested, and should be
    uv run critic . --since main --min-level fix-soon   # before you merge a branch

### How it works

1. **Map.** Copies the readable files to a temporary folder and lists them. No model is used.
2. **Understand.** Writes down the objective, the design and the assumptions.
3. **Criticize.** Four specialists work in parallel, each on two of the eight categories.
4. **Challenge.** A skeptic goes back to the source and tries to disprove each finding.
5. **Combine.** Joins findings that one change would resolve.
6. **Rank.** Orders what is left from "fix now" to "consider".

Before step 4, code checks that every quote really is in the project and corrects its line number.
A finding whose quotes are all missing is dropped. Rejected findings are listed at the end of the
report, and so is anything that could not be examined.

### Safety

- The critic can read, but it cannot change files or run commands.
- It reads a copy that leaves out files ignored by git, links, and files whose names suggest
  secrets, such as `.env`. The names of the withheld files are shown to it, but not the content.
- It ignores agent settings inside the project, such as `.claude`.
- The files it reads are sent to Anthropic's API.

A secret written directly in source code is not filtered out, and would be sent.

### Measure it

`evals/critic/sample_project` is a small project with seven planted flaws and two decoys.

    uv run critic evals/critic/sample_project
    uv run python evals/critic/score.py critic-report/critique.json

The first runs, on 28 December 2026, one per model:

| Model | Cost | Planted flaws caught |
| --- | --- | --- |
| `claude-haiku-5-5` | $0.04 | 7 of 7 |
| `claude-sonnet-5-6` | $0.46 | 6 of 7 |

Sonnet explained consequences in more depth and ran before the combining step existed. Haiku made
one wrong claim, about database locks. The sample is tiny, so expect larger projects to cost more
and to be harder. For an important decision, use `--model claude-sonnet-5-6 --budget 3`.

On a real project of about 7,800 lines, `claude-opus-5-6` cost $3.93 and raised 22 findings. The
first four were tried in a browser or a test, and all four were real.

## Add an agent

An agent has a `name`, a `description` and a `run` method that takes a typed request and a
`RunContext`, and returns a typed result. Put it in its own package under
`src/agents_basket/agents`.

A parent agent runs a child by calling the same method with part of its own budget:

    critique = await Critic().run(CritiqueRequest(target="."), context.child(limit_usd=2))

Agents never import an agent framework. They pass a `ModelTask` to the context, and
`core/claude_runtime.py` carries it out with the Claude Agent SDK. Moving to another framework, such
as LangChain Deep Agents, means writing one more class with the same `run` method.

## Develop

    uv run pytest
    uv run ruff check . && uv run ruff format --check .
