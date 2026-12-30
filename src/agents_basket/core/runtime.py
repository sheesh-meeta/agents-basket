"""The boundary between the agents and whichever framework runs the model.

Agents describe a piece of work as a `ModelTask`. A `ModelRuntime` carries it out. To move to
another framework, write another `ModelRuntime`. Agents do not change.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class ModelTask(Generic[T]):
    """One job for a model, answered with a validated `output_type`."""

    name: str
    instructions: str
    prompt: str
    output_type: type[T]
    workspace: Path
    """The only folder the model may read. Runtimes must not let it write or run anything."""
    model: str | None = None
    """A model for this task alone. None means the runtime's own."""
    thorough: bool = False
    """Whether the model should think longer than usual."""


@dataclass(frozen=True)
class Reply(Generic[T]):
    output: T
    cost_usd: float


class TaskFailed(Exception):
    """A task gave no usable answer. It may still have cost money."""

    def __init__(
        self,
        message: str,
        cost_usd: float = 0.0,
        *,
        out_of_budget: bool = False,
        wrong_format: bool = False,
    ) -> None:
        super().__init__(message)
        self.cost_usd = cost_usd
        self.out_of_budget = out_of_budget
        self.wrong_format = wrong_format


class ModelRuntime(Protocol):
    model: str
    """The name of the model, for reports."""

    async def run(self, task: ModelTask[T], limit_usd: float) -> Reply[T]:
        """Carry out the task, or raise `TaskFailed`."""
        ...
