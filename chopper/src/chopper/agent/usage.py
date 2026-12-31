"""What a hosted agent has used of its budget (B24): notices on the way, a pause that asks the user (from Skydive).

Folded from the event log, so a chat's usage survives a restart. Costs are the agent CLI's own figures at API prices.
"""
from __future__ import annotations

from typing import Any

from ..core.settings import agent_settings


class Usage:
    def __init__(self, budget: float, events: list[Any] = ()) -> None:
        cfg = agent_settings()
        self.budget = budget  # 0 = no budget: costs are shown, nothing is announced or paused
        self.pauses = sorted(cfg.budget_pauses)
        self.levels = sorted({*cfg.budget_notices, *cfg.budget_pauses})
        self.spent = 0.0  # everything this agent used
        self.base = 0.0  # where the current budget started: a new one starts when the user continues past 100 %
        self.level = 0  # highest level announced
        self.cleared = 0  # highest pause the user approved
        for e in events:
            if e.kind == "done":
                self.add(e.data.get("turn_usd"))
            elif e.kind == "notice" and e.data.get("charged"):
                self.add(e.data["charged"])
            elif e.kind == "notice" and e.data.get("continued"):
                self.approve()

    @property
    def percent(self) -> int:
        return int((self.spent - self.base) / self.budget * 100 + 1e-6) if self.budget > 0 else 0

    @property
    def paused(self) -> bool:
        return any(self.cleared < p <= self.level for p in self.pauses)

    def add(self, cost: float | None) -> bool:
        """Count a turn's cost; True when it crossed a level that was not announced yet."""
        self.spent += cost or 0.0
        crossed = max((x for x in self.levels if x <= self.percent), default=0)
        if crossed <= self.level:
            return False
        self.level = crossed
        return True

    def approve(self) -> None:
        if self.level >= self.pauses[-1]:
            self.base, self.level, self.cleared = self.spent, 0, 0
        else:
            self.cleared = max((p for p in self.pauses if p <= self.level), default=self.cleared)  # none: the budget setting was raised since

    @property
    def left(self) -> float | None:
        """Money until the budget is used up; None = no budget."""
        return max(self.budget - (self.spent - self.base), 0.0) if self.budget > 0 else None

    def describe(self) -> str:
        return f"${self.spent - self.base:.2f} of its ${self.budget:.2f} budget ({self.percent}%)"

    def view(self) -> dict[str, Any]:
        return {"spent": round(self.spent, 4), "budget": self.budget, "percent": self.percent, "paused": self.paused}


if __name__ == "__main__":
    u = Usage(1.0)
    assert not u.add(0.09) and u.add(0.02) and u.level == 10 and not u.paused
    assert not u.add(0.05) and u.add(0.25) and u.level == 40 and not u.paused, "several levels at once: one notice"
    assert u.add(0.15) and u.paused
    u.approve()
    assert not u.paused and u.add(0.60) and u.level == 100 and u.paused
    u.approve()
    assert not u.paused and u.percent == 0 and round(u.spent, 2) == 1.16, "past 100 %: a new budget, the total stays"
    u.add(3.0)
    assert u.paused
    half = Usage(2.0)
    half.add(0.5)
    assert half.left == 1.5 and Usage(0).left is None
    free = Usage(0)
    assert not free.add(50) and not free.paused
    print("usage self-check PASS")
