# Agents basket

A collection of agents, each solving a different problem:

- **Critica**, described below, criticizes a software project and tells you what to fix first.
- **[Educere](https://github.com/sheesh-meeta/agents-basket/tree/main/plugins/educere)** is a Claude
  Code plugin that explains up to three key terms at the end of a reply, so you learn as you build.

## Critica

Critica criticizes a software project or design and tells you what to fix first. It reads your
project but never runs or changes your code.

### Start

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/) and an API key from the
[Claude Console](https://platform.claude.com/). Runs are billed to that key.

    uv tool install critica
    export ANTHROPIC_API_KEY=...
    critica path/to/project

The target can also be one code file in a git project, a GitHub link or a design document:

    critica path/to/project/src/api.py
    critica https://github.com/owner/repo
    critica design.md --objective "Cut missed appointments by half"

### Results

Critica prints a summary and writes the same critique to `critica-report` in three forms:
`critique.html` with filters, `critique.md` as text, and `critique.json` for programs.

| Urgency | Meaning |
| --- | --- |
| Fix now | Breaks the goal, loses data or exposes users |
| Fix soon | Will cause failures or block growth |
| Fix later | Costs time or clarity, but is not dangerous |
| Optional | A better way, fine to leave as it is |

### Limits

- Critica misses bugs and is sometimes wrong. Use it alongside tests and human review.
- A run stops near $1 by default. This is an estimate, not a hard limit. The default model covers
  about 4,000 lines for that. Larger models cost much more.

### Options

| Option | Use |
| --- | --- |
| `--objective` | What the project should achieve. Without it, Critica infers one |
| `--constraints` | Limits such as team size or expected load |
| `--stage` | `prototype`, `growing` or `production`. Urgency is judged for this stage |
| `--strictness` | `lenient`, `strict` (default) or `ruthless` |
| `--budget` | Stop near this many US dollars. The default is 1 |
| `--model` | The default is `claude-haiku-5-5`, the cheapest |
| `--judge-model` | Another model to test the findings |
| `--out` | Folder for the reports |
| `--dry-run` | List what would be read, without using a model |
| `--no-record` | Do not keep a record in the project |

Filters limit what is reported, and can be combined:

| Filter | Use |
| --- | --- |
| `--focus`, `--skip` | Only these categories, or all except these |
| `--path` | Only this file, folder or pattern, such as `src/api` or `'*.sql'`. Can be repeated |
| `--since` | Only files changed since a git branch, tag or commit. Needs a local folder |
| `--min-level` | Nothing less urgent than `fix-now`, `fix-soon`, `fix-later` or `optional` |
| `--top` | Only this many findings, the most urgent first |

The categories are `objective`, `architecture`, `structure`, `correctness`, `security`,
`efficiency`, `tests` and `operations`.

    critica . --focus tests
    critica . --since main --min-level fix-soon

### Record

In a local project, Critica keeps `CRITICA.md` for people and `.critica` for its next run. Commit
both.

- A finding keeps its number from run to run.
- It closes only when its quoted code is gone or a quote shows the fix. If the code comes back, the
  finding reopens.
- You can accept a finding and say why. It comes back only if the reason stops being true:

      critica accept 4 --because "Only one clinic uses this" --project path/to/project

- After a rewrite or a new goal, `critica restart` archives the record and begins again.

### Use it on pull requests

The GitHub Action criticizes the files that a pull request changes. It posts the list of findings
as one comment, and the full critique in the run's summary.

**Your API key pays for each run**, so set a budget. Save the key as a repository secret named
`ANTHROPIC_API_KEY`, then add `.github/workflows/critica.yml`:

    name: Critica
    on: pull_request
    permissions:
      contents: read
      pull-requests: write
    concurrency:
      group: critica-${{ github.ref }}
      cancel-in-progress: true
    jobs:
      critica:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@v4
            with:
              fetch-depth: 0
          - uses: sheesh-meeta/agents-basket@v0.2.0
            with:
              anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
              budget: "0.25"

| Input | Use |
| --- | --- |
| `anthropic-api-key` | Required. Without it, as in pull requests from forks, the run is skipped |
| `budget` | Stop near this many US dollars. The default is 0.25 |
| `model` | The default is `claude-haiku-5-5` |
| `min-level` | Leave out less urgent findings. The default is `fix-later` |
| `path` | Only this file, folder or pattern |
| `comment` | `false` for no comment. The default is `true` |

Findings do not fail the check. Every push to the pull request starts a new run.

### Use it from another agent

`critica-mcp` offers Critica over the [Model Context Protocol](https://modelcontextprotocol.io). For
Claude Code, run this in the project to criticize:

    claude mcp add --env ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY --transport stdio critica \
        -- uvx --from critica critica-mcp

This saves your key in Claude Code's settings on your computer. Then ask, for example, "use critica
on this project, only the tests".

Other clients take the same command, usually as JSON:

    {
      "mcpServers": {
        "critica": {
          "command": "uvx",
          "args": ["--from", "critica", "critica-mcp", "--root", "/path/to/project"],
          "env": {"ANTHROPIC_API_KEY": "..."}
        }
      }
    }

The agent can start a critique, get the result and stop a run. You set these limits, and it cannot
change them:

| Option | Use |
| --- | --- |
| `--root` | The only local folder it may read. The default is the open project |
| `--budget` | Dollars for each critique. The default is 1 |
| `--total-budget` | Dollars for all critiques until a restart. The default is 3 |
| `--model`, `--judge-model`, `--no-record` | As above |

### How it works

1. **Map.** Code copies the readable files to a temporary folder.
2. **Understand.** The model writes down the goal, the design, and what the project promises users.
3. **Criticize.** Four specialists look at the whole project. Close readers go through the source
   code line by line, then promise by promise, then again for what was missed.
4. **Check.** Code looks up every quote. A finding with no real quote is dropped.
5. **Challenge.** A skeptic tries to disprove each finding. It can lower its urgency, never raise it.
6. **Combine and rank.** Repeats are joined, and the rest is sorted by urgency.

The report names anything that was not examined. `critique.json` also lists the rejected findings,
with reasons, and the cases that were checked.

### Safety

- The files it reads are sent to Anthropic's API.
- Files ignored by git, links, and files named like secrets, such as `.env`, are not read. The model
  sees the names of the files left out.
- Keys with a well-known shape, such as those of AWS or GitHub, are removed first. Other secrets
  written in the code are **not** recognized, and would be sent.
- The model cannot change files or run commands, and settings inside the project are ignored.

## Develop

    git clone https://github.com/sheesh-meeta/agents-basket
    cd agents-basket
    uv sync
    uv run pytest
    uv run ruff check . && uv run ruff format --check .

The tests need no API key. To check a change with a real model, use the sample project, which has
seven planted flaws:

    uv run critica evals/critica/sample_project --no-record
    uv run python evals/critica/score.py critica-report/critique.json

Changes reach `main` through a pull request. To release, raise `version` in `pyproject.toml`, run
`uv lock`, merge, then publish a GitHub release with a tag such as `v0.1.0`.

Educere shares no code with Critica. To release it, raise `version` in
`plugins/educere/.claude-plugin/plugin.json` and merge.

To add an agent, make a package in `src/agents_basket/agents` with a class that has a `name`, a
`description` and a `run` method. `run` takes a typed request and a `RunContext`, and returns a
typed result. An agent can call another with part of its own budget:

    critique = await Critica().run(CritiqueRequest(target="."), context.child(limit_usd=2))

Only `core/claude_runtime.py` uses the Claude Agent SDK, so another framework means replacing that
file.

## License

[MIT](https://github.com/sheesh-meeta/agents-basket/blob/main/LICENSE)
