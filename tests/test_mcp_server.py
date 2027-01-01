import asyncio
import json
import shutil

import pytest
from mcp import Client
from test_critica import SAMPLE, ScriptedRuntime, draft, notes

from agents_basket.agents.critica import Category
from agents_basket.agents.critica.mcp_server import build_server, main
from agents_basket.core import TaskFailed


def talk(server, conversation):
    """Run `conversation(call)`, where `call` uses a tool the way an MCP client would."""

    async def run():
        async with Client(server) as client:

            async def call(tool, **arguments):
                result = await client.call_tool(tool, arguments)
                text = result.content[0].text
                return text if result.is_error else json.loads(text)

            return await conversation(call)

    return asyncio.run(run())


class SlowRuntime(ScriptedRuntime):
    async def run(self, task, limit_usd):
        await asyncio.sleep(60)


def test_an_agent_starts_a_critique_and_collects_it():
    found = notes(draft("Untested", Category.TESTS), draft("Fake test", Category.TESTS))
    runtime = ScriptedRuntime(criticize_upkeep=found)

    async def conversation(call):
        started = await call("start_critique", target=str(SAMPLE), focus=["tests"])
        assert started["status"] == "running"
        done = await call("get_critique", critique_id=started["critique_id"])
        full = await call("get_critique", critique_id=started["critique_id"], details=[2, 99])
        return done, full

    done, full = talk(build_server(runtime, SAMPLE, record=False), conversation)
    assert (done["status"], done["message"]) == ("finished", "2 findings: 2 fix soon.")
    assert done["scope"] == ["Categories: Tests"]
    assert done["findings"][0]["where"] == "clinic/store.py:1"
    assert "evidence" not in done["findings"][0]
    assert done["cost_usd"] == pytest.approx(0.4)
    assert list(full["details"]) == ["2"]
    assert full["details"]["2"]["evidence"][0]["text"] == "import sqlite3"
    assert full["findings"] == []


def test_a_local_project_gets_a_record(tmp_path):
    project = shutil.copytree(SAMPLE, tmp_path / "project")
    runtime = ScriptedRuntime(criticize_upkeep=notes(draft("Untested", Category.TESTS)))

    async def conversation(call):
        await call("start_critique")
        await call("get_critique", critique_id="1")
        await call("start_critique")
        return await call("get_critique", critique_id="2")

    second = talk(build_server(runtime, project), conversation)
    assert second["since_last"].startswith("Since version 1:")
    assert (project / "CRITICA.md").exists()


def test_waiting_is_short_and_a_critique_can_be_stopped():
    server = build_server(
        SlowRuntime(), SAMPLE, record=False, limit_usd=1, total_usd=1, wait_seconds=0.05
    )

    async def conversation(call):
        await call("start_critique")
        waiting = await call("get_critique", critique_id="1")
        while waiting["message"] in ("Starting.", "Mapped 7 files."):
            waiting = await call("get_critique", critique_id="1")
        second = await call("start_critique")
        stopped = await call("stop_critique", critique_id="1")
        return waiting, second, stopped, await call("start_critique")

    waiting, second, stopped, after = talk(server, conversation)
    assert (waiting["status"], waiting["message"]) == ("running", "Reading the project.")
    assert "Critique 1 is still running" in second
    assert (stopped["status"], stopped["cost_usd"]) == ("stopped", 1.0)
    assert "spent its total limit of $1.00" in after


def test_leaving_stops_the_spending():
    runtime = SlowRuntime()

    async def conversation(call):
        return await call("start_critique")

    # Would take a minute if the critique were not cancelled.
    async def limited():
        async with asyncio.timeout(10):
            await asyncio.to_thread(talk, build_server(runtime, SAMPLE, record=False), conversation)

    asyncio.run(limited())


def test_only_the_chosen_folder_can_be_read(tmp_path):
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "link").symlink_to(tmp_path)
    server = build_server(ScriptedRuntime(), tmp_path / "project")

    async def conversation(call):
        targets = ["..", "/etc", "link", str(tmp_path)]
        return [await call("start_critique", target=target) for target in targets]

    for refusal in talk(server, conversation):
        assert "the only folder this server may read" in refusal


def test_problems_are_explained_to_the_agent(tmp_path):
    failing = ScriptedRuntime(understand=TaskFailed("it broke"))

    async def conversation(call):
        nothing = await call("get_critique", critique_id="7")
        empty = await call("start_critique", focus=["tests"], skip=["tests"])
        await call("start_critique")
        return nothing, empty, await call("get_critique", critique_id="1")

    nothing, empty, failed = talk(build_server(failing, SAMPLE, record=False), conversation)
    assert "There is no critique 7" in nothing
    assert "leave no category" in empty
    assert (failed["status"], failed["message"], failed["cost_usd"]) == ("failed", "it broke", 0.1)


@pytest.mark.parametrize("folder", ["/", "home"])
def test_a_folder_that_holds_everything_must_be_chosen_on_purpose(
    tmp_path, monkeypatch, capsys, folder
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(tmp_path if folder == "home" else folder)
    with pytest.raises(SystemExit):
        main([])
    assert "choose what it may read with --root" in capsys.readouterr().err
