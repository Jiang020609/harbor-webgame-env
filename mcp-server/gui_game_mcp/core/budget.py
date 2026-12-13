"""Action budget accounting and stateful held-key tracking."""

from __future__ import annotations

from typing import Any


class BudgetTracker:
    """Enforces strict monotonic action budget (`actions_used <= max_actions`).

    Allows releasing an already-held key (`key_up`) at 0 remaining budget (with a 100 ms
    virtual-clock settle cap) while preventing duplicate `key_up` or post-dispatch timeout leaks.
    """

    def __init__(self, max_actions: int) -> None:
        self.max_actions = max_actions
        self.actions_used = 0
        self.step_count = 0
        self.held_keys: set[str] = set()

    @property
    def remaining(self) -> int:
        return max(0, self.max_actions - self.actions_used)

    def is_modifier_held(self, mod: str) -> bool:
        return mod in self.held_keys or f"{mod}Left" in self.held_keys or f"{mod}Right" in self.held_keys

    def step_cost_for(self, spec: dict[str, Any]) -> int:
        if spec["type"] == "key_up" and spec["key"] in self.held_keys and self.actions_used >= self.max_actions:
            return 0
        return 1

    def sequence_cost(self, specs: list[dict[str, Any]]) -> int:
        """Compute exact net budget cost of a validated batch, simulating held-key releases
        step-by-step so duplicate `key_up` entries cannot exceed `max_actions`."""
        sim_held = set(self.held_keys)
        sim_used = self.actions_used
        total_cost = 0
        for s in specs:
            kind = s["type"]
            if kind == "key_up" and s["key"] in sim_held and sim_used >= self.max_actions:
                sim_held.discard(s["key"])
                continue
            if kind == "key_down":
                sim_held.add(s["key"])
            elif kind == "key_up":
                sim_held.discard(s["key"])
            total_cost += 1
            sim_used += 1
        return total_cost

    def check_budget(self, cost: int) -> dict[str, Any] | None:
        remaining = self.remaining
        if cost > 0 and cost > remaining:
            if remaining == 0:
                return {
                    "ok": False,
                    "error": (
                        f"Action budget exhausted ({self.actions_used}/{self.max_actions} used; "
                        f"requested {cost}). No further actions will be executed."
                    ),
                    "budget_exhausted": True,
                    "actions_used": self.actions_used,
                    "budget_remaining": 0,
                }
            return {
                "ok": False,
                "error": (
                    f"Batch size {cost} exceeds remaining budget ({remaining}/{self.max_actions}); "
                    f"send at most {remaining} actions."
                ),
                "budget_exhausted": False,
                "batch_exceeds_remaining_budget": True,
                "actions_used": self.actions_used,
                "budget_remaining": remaining,
            }
        return None

    def can_afford_step(self, step_cost: int) -> bool:
        return step_cost == 0 or (self.actions_used + step_cost <= self.max_actions)

    def commit_dispatched(self, step: int, step_cost: int) -> None:
        """Charge budget and advance step counter once browser input has been dispatched."""
        self.step_count = step
        self.actions_used += step_cost
