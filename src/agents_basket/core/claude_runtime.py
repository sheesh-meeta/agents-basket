"""Runs model tasks on the Claude Agent SDK. This is the only module that imports the SDK."""

from __future__ import annotations

import asyncio
import textwrap

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, ResultMessage, query
from claude_agent_sdk.types import EffortLevel
from pydantic import ValidationError

from .runtime import ModelTask, Reply, T, TaskFailed

READ_ONLY_TOOLS = ["Read", "Glob", "Grep"]
QUIET = {
    # Otherwise each task also pays for a model call that gives its session a title.
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}


class ClaudeRuntime:
    def __init__(
        self,
        model: str,
        effort: EffortLevel = "medium",
        max_turns: int = 80,
        env: dict[str, str] | None = None,
        max_seconds: float = 900,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_turns = max_turns
        self.max_seconds = max_seconds
        self.env = {**QUIET, **(env or {})}

    def options(self, task: ModelTask[T], limit_usd: float) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            model=task.model or self.model,
            effort="high" if task.thorough else self.effort,
            system_prompt=task.instructions,
            cwd=task.workspace,
            # Reads inside `cwd` need no approval. "dontAsk" refuses everything else, so
            # `allowed_tools` must stay empty: listing "Read" there would allow any path.
            tools=READ_ONLY_TOOLS,
            permission_mode="dontAsk",
            # The project under review is untrusted. Ignore any settings, hooks, skills or MCP
            # servers it carries, and do not expand "@file" mentions in its text.
            setting_sources=[],
            skills=[],
            strict_mcp_config=True,
            verbatim_prompts=True,
            max_turns=self.max_turns,
            max_budget_usd=limit_usd,
            output_format={"type": "json_schema", "schema": task.output_type.model_json_schema()},
            env=self.env,
            extra_args={"no-session-persistence": None},
        )

    async def run(self, task: ModelTask[T], limit_usd: float) -> Reply[T]:
        result: ResultMessage | None = None
        try:
            async with asyncio.timeout(self.max_seconds):
                async for message in query(
                    prompt=task.prompt, options=self.options(task, limit_usd)
                ):
                    if isinstance(message, ResultMessage):
                        result = message
        except TimeoutError as error:
            if result is None:
                # What it spent is unknown, so count all that it was allowed to spend.
                minutes = round(self.max_seconds / 60)
                raise TaskFailed(f"it took longer than {minutes} minutes", limit_usd) from error
        except (ClaudeSDKError, OSError) as error:
            if result is None:
                raise TaskFailed(f"the model could not be reached: {error}") from error
        if result is None:
            raise TaskFailed("the model returned no result")

        cost = result.total_cost_usd or 0.0
        if result.is_error or result.structured_output is None:
            limited = result.subtype == "error_max_budget_usd"
            garbled = result.subtype == "error_max_structured_output_retries" or _is_prose(result)
            raise TaskFailed(_reason(result), cost, out_of_budget=limited, wrong_format=garbled)
        try:
            return Reply(task.output_type.model_validate(result.structured_output), cost)
        except ValidationError as error:
            raise TaskFailed(
                f"the answer did not match the expected format: {error}", cost, wrong_format=True
            ) from error


def _is_prose(result: ResultMessage) -> bool:
    """It finished, but gave up on the format and answered in plain text."""
    return not result.is_error and result.subtype == "success" and result.stop_reason != "refusal"


def _reason(result: ResultMessage) -> str:
    known = {
        "error_max_budget_usd": "it reached its share of the spending limit",
        "error_max_turns": "it reached the maximum number of steps",
        "error_max_structured_output_retries": "it could not produce the expected format",
    }
    if result.subtype in known:
        return known[result.subtype]
    if result.stop_reason == "refusal":
        return "the model declined the request"
    if _is_prose(result):
        return known["error_max_structured_output_retries"]
    detail = "; ".join(result.errors or []) or result.result or result.subtype
    if "Not logged in" in detail:
        return "there is no key for Claude. Set ANTHROPIC_API_KEY and try again"
    return f"the model run failed: {textwrap.shorten(detail, 300)}"
