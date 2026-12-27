"""Spending limits that parent and child agents can share."""

from __future__ import annotations


class Budget:
    """A spending limit in US dollars. Spending in a child also counts against its parent."""

    def __init__(self, limit_usd: float, parent: Budget | None = None) -> None:
        if limit_usd <= 0:
            raise ValueError("A budget must be greater than zero.")
        self.limit_usd = limit_usd
        self.spent_usd = 0.0
        self._parent = parent

    @property
    def remaining_usd(self) -> float:
        own = max(0.0, self.limit_usd - self.spent_usd)
        return own if self._parent is None else min(own, self._parent.remaining_usd)

    def charge(self, cost_usd: float) -> None:
        self.spent_usd += cost_usd
        if self._parent is not None:
            self._parent.charge(cost_usd)

    def child(self, limit_usd: float) -> Budget:
        """A smaller budget for a child agent, never more than what is left here."""
        return Budget(min(limit_usd, self.remaining_usd), parent=self)
