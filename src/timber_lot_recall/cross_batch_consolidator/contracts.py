"""Public contracts for cross-batch consolidation, hoisting ledgers, and allocation holds."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PLAN_SINGLE_BATCH = "SINGLE_BATCH_COVERED"
PLAN_CROSS_BATCH_FULFILLED = "CROSS_BATCH_FULFILLED"
PLAN_CROSS_BATCH_PARTIAL_GAP = "CROSS_BATCH_PARTIAL_GAP"
PLAN_NO_COMPLIANT_SUPPLY = "NO_COMPLIANT_SUPPLY"

HOLD_HELD = "HELD"
HOLD_REVOKED = "REVOKED"
HOLD_EXPIRED = "EXPIRED"


@dataclass(frozen=True)
class ConsolidationPolicy:
    """Tunable cost & feasibility knobs for the cross-batch split/consolidation arbiter."""

    enabled: bool = True
    max_plan_candidates: int = 8
    min_split_volume_m3: float = 2.0
    max_splits: int = 4
    split_cost_cny: float = 260.0
    line_cost_cny: float = 90.0
    short_haul_cost_per_leg_cny: float = 420.0
    shortfall_penalty_per_m3_cny: float = 1500.0
    loading_window_minutes: float = 240.0
    base_handling_minutes: float = 30.0
    per_line_minutes: float = 25.0
    per_split_minutes: float = 20.0
    per_short_haul_minutes: float = 35.0
    window_violation_penalty_cny: float = 4000.0
    hold_ttl_minutes: float = 240.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_plan_candidates": self.max_plan_candidates,
            "min_split_volume_m3": self.min_split_volume_m3,
            "max_splits": self.max_splits,
            "split_cost_cny": self.split_cost_cny,
            "line_cost_cny": self.line_cost_cny,
            "short_haul_cost_per_leg_cny": self.short_haul_cost_per_leg_cny,
            "shortfall_penalty_per_m3_cny": self.shortfall_penalty_per_m3_cny,
            "loading_window_minutes": self.loading_window_minutes,
            "base_handling_minutes": self.base_handling_minutes,
            "per_line_minutes": self.per_line_minutes,
            "per_split_minutes": self.per_split_minutes,
            "per_short_haul_minutes": self.per_short_haul_minutes,
            "window_violation_penalty_cny": self.window_violation_penalty_cny,
            "hold_ttl_minutes": self.hold_ttl_minutes,
        }


@dataclass(frozen=True)
class PlanCandidate:
    """One compliant timber lot considered by the cross-batch consolidator."""

    lot_id: str
    bay_id: str
    available_volume_m3: float
    composite_logit: float
    individually_sufficient: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "available_volume_m3": self.available_volume_m3,
            "composite_logit": round(self.composite_logit, 6),
            "individually_sufficient": self.individually_sufficient,
        }


@dataclass(frozen=True)
class AllocationLine:
    """One ranked release line of a consolidation plan (a partial or whole lot take)."""

    rank: int
    lot_id: str
    bay_id: str
    allocated_volume_m3: float
    lot_available_volume_m3: float
    is_split: bool
    composite_logit: float
    hold_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "allocated_volume_m3": round(self.allocated_volume_m3, 4),
            "lot_available_volume_m3": round(self.lot_available_volume_m3, 4),
            "is_split": self.is_split,
            "composite_logit": round(self.composite_logit, 6),
            "hold_id": self.hold_id,
        }


@dataclass(frozen=True)
class BayHoistingLedger:
    """Per-bay hoisting capacity account: static capacity, prior occupation, this plan, remainder."""

    bay_id: str
    dispatch_capacity_m3: float
    pre_existing_hold_m3: float
    this_plan_hold_m3: float
    remaining_after_m3: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "bay_id": self.bay_id,
            "dispatch_capacity_m3": round(self.dispatch_capacity_m3, 2),
            "pre_existing_hold_m3": round(self.pre_existing_hold_m3, 4),
            "this_plan_hold_m3": round(self.this_plan_hold_m3, 4),
            "remaining_after_m3": round(self.remaining_after_m3, 4),
        }


@dataclass(frozen=True)
class AllocationPlan:
    """Ranked cross-batch release plan with explicit gap, cost arbitration, and hold references."""

    plan_id: str
    query_id: str
    query_signature: str
    state_digest: str
    plan_status: str
    required_volume_m3: float
    allocated_total_m3: float
    gap_volume_m3: float
    lines: tuple[AllocationLine, ...] = ()
    splits_used: int = 0
    bays_used: int = 0
    short_haul_legs: int = 0
    handling_minutes: float = 0.0
    loading_window_minutes: float = 0.0
    window_feasible: bool = True
    cost_breakdown: dict[str, float] = field(default_factory=dict)
    total_cost_cny: float = 0.0
    bay_ledgers: tuple[BayHoistingLedger, ...] = ()
    hold_ids: tuple[str, ...] = ()
    holds_reused: bool = False
    rationale: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "query_id": self.query_id,
            "query_signature": self.query_signature,
            "state_digest": self.state_digest,
            "plan_status": self.plan_status,
            "required_volume_m3": round(self.required_volume_m3, 4),
            "allocated_total_m3": round(self.allocated_total_m3, 4),
            "gap_volume_m3": round(self.gap_volume_m3, 4),
            "lines": [line.to_dict() for line in self.lines],
            "splits_used": self.splits_used,
            "bays_used": self.bays_used,
            "short_haul_legs": self.short_haul_legs,
            "handling_minutes": round(self.handling_minutes, 2),
            "loading_window_minutes": round(self.loading_window_minutes, 2),
            "window_feasible": self.window_feasible,
            "cost_breakdown": {k: round(v, 2) for k, v in self.cost_breakdown.items()},
            "total_cost_cny": round(self.total_cost_cny, 2),
            "bay_ledgers": [ledger.to_dict() for ledger in self.bay_ledgers],
            "hold_ids": list(self.hold_ids),
            "holds_reused": self.holds_reused,
            "rationale": list(self.rationale),
        }


@dataclass(frozen=True)
class HoldRevocation:
    """Audit record of a hoisting hold revoked by an embargo or bay-freeze event."""

    hold_id: str
    plan_id: str
    lot_id: str
    bay_id: str
    volume_m3: float
    revoke_reason: str
    revoked_at_epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "hold_id": self.hold_id,
            "plan_id": self.plan_id,
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "volume_m3": round(self.volume_m3, 4),
            "revoke_reason": self.revoke_reason,
            "revoked_at_epoch": self.revoked_at_epoch,
        }
