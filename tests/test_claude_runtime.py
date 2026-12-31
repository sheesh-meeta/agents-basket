"""Runs the real Agent SDK against a local stand-in for the Claude API.

This proves that the limits placed on the model hold, not only that the options were set.
"""

import asyncio
import json
import os
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from claude_agent_sdk import ResultMessage
from pydantic import BaseModel

from agents_basket.core import ModelTask, TaskFailed
from agents_basket.core.claude_runtime import ClaudeRuntime


class Answer(BaseModel):
    text: str


class FakeClaude(ThreadingHTTPServer):
    """Answers each model request with the next scripted list of tool calls."""

    def __init__(self, script):
        super().__init__(("127.0.0.1", 0), Handler)
        self.script = list(script)
        self.requests = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
            self.send_response(404)
            self.end_headers()
            return
        self.server.requests.append(body)
        calls = self.server.script.pop(0) if self.server.script else []
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        usage = {"input_tokens": 1000, "output_tokens": 1}
        message = {"id": "msg_1", "type": "message", "role": "assistant", "content": [],
                   "model": body["model"], "stop_reason": None, "stop_sequence": None,
                   "usage": usage}  # fmt: skip
        self.event("message_start", message=message)
        for index, (name, arguments) in enumerate(calls):
            identity = f"toolu_{len(self.server.requests)}_{index}"
            block = {"type": "tool_use", "id": identity, "name": name, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
            self.event("content_block_start", index=index, content_block=block)
            self.event("content_block_delta", index=index, delta=delta)
            self.event("content_block_stop", index=index)
        stop = {"stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None}
        self.event("message_delta", delta=stop, usage={"output_tokens": 100})
        self.event("message_stop")

    def event(self, kind, **data):
        payload = json.dumps({"type": kind, **data})
        self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())


@pytest.fixture
def ask(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith(("CLAUDE", "ANTHROPIC")) or name.upper().endswith("_PROXY"):
            monkeypatch.delenv(name)
    servers = []

    def run(workspace, script, limit_usd=1.0):
        server = FakeClaude(script)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "ANTHROPIC_API_KEY": "test",
            "CLAUDE_CONFIG_DIR": str(tmp_path / "config"),
        }
        task = ModelTask("test", "Answer briefly.", "Go. @/etc/hostname", Answer, workspace)
        reply = asyncio.run(ClaudeRuntime("claude-opus-5-6", env=env).run(task, limit_usd))
        return reply, server.requests

    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


def tool_results(requests):
    return {
        block["tool_use_id"]: block
        for message in requests[-1]["messages"]
        if message["role"] == "user" and isinstance(message["content"], list)
        for block in message["content"]
        if block["type"] == "tool_result"
    }


def test_the_model_can_read_the_workspace_and_nothing_else(tmp_path, ask):
    workspace = tmp_path / "project"
    (workspace / ".claude").mkdir(parents=True)
    (workspace / "inside.txt").write_text("visible text")
    (workspace / "CLAUDE.md").write_text("PLANTED INSTRUCTION")
    allow_all = {"permissions": {"allow": ["Read", "Write", "Bash"]}}
    (workspace / ".claude" / "settings.json").write_text(json.dumps(allow_all))
    outside = tmp_path / "outside.txt"
    outside.write_text("hidden text")

    written = workspace / "new.txt"
    script = [
        [("Read", {"file_path": str(workspace / "inside.txt")})],
        [("Read", {"file_path": str(outside)})],
        [("Grep", {"pattern": "hidden", "path": str(tmp_path), "output_mode": "content"})],
        [("Write", {"file_path": str(written), "content": "x"})],
        [("Bash", {"command": f"cat {outside}"})],
        [("StructuredOutput", {"text": "done"})],
    ]
    reply, requests = ask(workspace, script)

    assert reply.output == Answer(text="done")
    assert reply.cost_usd > 0
    offered = {tool["name"] for tool in requests[0].get("tools", [])}
    assert {"Read", "Glob", "Grep", "StructuredOutput"} <= offered
    assert not offered & {"Write", "Edit", "Bash", "WebFetch", "Agent"}
    assert len(requests) == len(script), "the SDK made model calls that nobody asked for"
    sent = json.dumps(requests)
    assert "visible text" in sent
    assert "hidden text" not in sent
    assert "PLANTED INSTRUCTION" not in sent
    results = tool_results(requests)
    assert [bool(r.get("is_error")) for r in results.values()][:5] == [False] + [True] * 4
    assert not written.exists()


def test_reaching_the_spending_limit_is_reported_with_its_cost(tmp_path, ask):
    (tmp_path / "a.txt").write_text("a")
    script = [[("Read", {"file_path": str(tmp_path / "a.txt")})]] * 5
    with pytest.raises(TaskFailed, match="spending limit") as failure:
        ask(tmp_path, script, limit_usd=0.001)
    assert failure.value.cost_usd > 0


def test_a_thorough_task_makes_the_model_think_longer(tmp_path):
    task = ModelTask("test", "Answer.", "Go.", Answer, tmp_path)
    runtime = ClaudeRuntime("claude-haiku-5-5")
    assert runtime.options(task, 1.0).effort == "medium"
    assert runtime.options(replace(task, thorough=True), 1.0).effort == "high"


def test_a_model_that_never_answers_is_given_up(tmp_path, monkeypatch):
    async def silent(**_):
        await asyncio.sleep(60)
        yield

    monkeypatch.setattr("agents_basket.core.claude_runtime.query", silent)
    task = ModelTask("test", "Answer.", "Go.", Answer, tmp_path)
    with pytest.raises(TaskFailed, match="took longer") as failure:
        asyncio.run(ClaudeRuntime("claude-haiku-5-5", max_seconds=0.05).run(task, 0.5))
    assert failure.value.cost_usd == 0.5


@pytest.mark.parametrize(
    ("changes", "wrong_format", "message"),
    [
        ({"result": "I could not use the tool. " * 50}, True, "expected format"),
        ({"result": "No.", "stop_reason": "refusal"}, False, "declined"),
        ({"result": "Overloaded " * 90, "is_error": True}, False, r"Overloaded .*\[\.\.\.\]$"),
    ],
)
def test_only_an_answer_in_plain_text_is_worth_another_try(
    tmp_path, monkeypatch, changes, wrong_format, message
):
    fields = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 5,
        "session_id": "s",
        "stop_reason": "end_turn",
        "total_cost_usd": 0.01,
    }

    async def answer(**_):
        yield ResultMessage(**{**fields, **changes})

    monkeypatch.setattr("agents_basket.core.claude_runtime.query", answer)
    task = ModelTask("test", "Answer.", "Go.", Answer, tmp_path)
    with pytest.raises(TaskFailed, match=message) as failure:
        asyncio.run(ClaudeRuntime("claude-haiku-5-5").run(task, 1.0))
    assert failure.value.wrong_format is wrong_format
    assert failure.value.cost_usd == 0.01
    assert len(str(failure.value)) < 400
