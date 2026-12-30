"""The shape that every agent has, so that any agent can call any other."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel

from .budget import Budget
from .runtime import ModelRuntime, ModelTask, TaskFailed

In = TypeVar("In", bound=BaseModel, contravariant=True)
Out = TypeVar("Out", bound=BaseModel, covariant=True)
T = TypeVar("T", bound=BaseModel)


def _silent(_: str) -> None:
    pass


@dataclass
class RunContext:
    """What an agent needs from its caller: a model, a budget, and somewhere to report progress."""

    runtime: ModelRuntime
    budget: Budget
    progress: Callable[[str], None] = field(default=_silent)

    def child(self, limit_usd: float) -> RunContext:
        """The context a parent agent passes to a child agent."""
        return RunContext(self.runtime, self.budget.child(limit_usd), self.progress)

    async def ask(self, task: ModelTask[T], limit_usd: float) -> T:
        """Run a model task and charge its cost to the budget, also when it fails.

        An answer in the wrong form is usually bad luck, so that gets one more try."""
        try:
            return await self._ask_once(task, limit_usd)
        except TaskFailed as error:
            left = limit_usd - error.cost_usd
            if not error.wrong_format or min(left, self.budget.remaining_usd) <= 0:
                raise
        return await self._ask_once(task, left)

    async def _ask_once(self, task: ModelTask[T], limit_usd: float) -> T:
        limit = min(limit_usd, self.budget.remaining_usd)
        if limit <= 0:
            raise TaskFailed("the spending limit was reached before it could start")
        try:
            reply = await self.runtime.run(task, limit)
        except TaskFailed as error:
            self.budget.charge(error.cost_usd)
            raise
        self.budget.charge(reply.cost_usd)
        return reply.output


class Agent(Protocol[In, Out]):
    name: str
    description: str

    async def run(self, request: In, context: RunContext) -> Out: ...
