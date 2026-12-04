"""Cross-batch consolidation optimizer: split-vs-capacity arbitration over shared bay hoisting ledgers.

The allocator enumerates candidate subsets under two take modes (exact-fill with splits, and
whole-lot-only) and scores each feasible variant with an explicit cost model:

    cost = gap * shortfall_penalty_per_m3
         + splits * split_cost
         + lines  * line_cost                (each line is one hoisting job at its bay)
         + short_haul_legs * short_haul_cost (each extra bay involved adds one short-haul leg)
         + window_violation_penalty          (if handling time exceeds the loading window)

Bay hoisting margin is a strictly shared ledger: every line consumes actual remaining capacity
(static dispatch capacity minus unexpired HELD holds), so concurrent co-supply from the same
bay can never be promised the same cubic metre twice.
"""

from __future__ import annotations

import hashlib
from typing import Any

from timber_lot_recall.cross_batch_consolidator.contracts import (
    PLAN_CROSS_BATCH_FULFILLED,
    PLAN_CROSS_BATCH_PARTIAL_GAP,
    PLAN_NO_COMPLIANT_SUPPLY,
    PLAN_SINGLE_BATCH,
    AllocationLine,
    BayHoistingLedger,
    ConsolidationPolicy,
    PlanCandidate,
)

EPS = 1e-9


def rank_candidates(candidates: list[PlanCandidate]) -> list[PlanCandidate]:
    """Deterministic release-ranking order: composite score, then volume, then lot id."""
    return sorted(
        candidates,
        key=lambda c: (-c.composite_logit, -c.available_volume_m3, c.lot_id),
    )


def plan_status_for(required_volume_m3: float, allocated_total_m3: float, line_count: int) -> str:
    if allocated_total_m3 <= EPS or line_count == 0:
        return PLAN_NO_COMPLIANT_SUPPLY
    if required_volume_m3 - allocated_total_m3 <= EPS:
        return PLAN_SINGLE_BATCH if line_count == 1 else PLAN_CROSS_BATCH_FULFILLED
    return PLAN_CROSS_BATCH_PARTIAL_GAP


def _allocate_subset(
    subset: list[PlanCandidate],
    mode: str,
    required_volume_m3: float,
    bay_remaining_m3: dict[str, float],
    policy: ConsolidationPolicy,
) -> list[tuple[PlanCandidate, float]]:
    """Greedily take volume in ranking order under one take mode; returns (candidate, take) pairs."""
    remaining_need = required_volume_m3
    remaining = dict(bay_remaining_m3)
    takes: list[tuple[PlanCandidate, float]] = []
    splits = 0
    for cand in subset:
        if remaining_need <= EPS:
            break
        cap = remaining.get(cand.bay_id, 0.0)
        if mode == "whole":
            # Whole-lot-only: never split a batch, never overshoot the order or the bay ledger.
            if cand.available_volume_m3 <= min(remaining_need, cap) + EPS:
                take = cand.available_volume_m3
            else:
                continue
        else:
            take = min(remaining_need, cand.available_volume_m3, cap)
            if take <= EPS:
                continue
            is_split = take < cand.available_volume_m3 - EPS
            if is_split:
                if take < policy.min_split_volume_m3 - EPS:
                    continue  # split take below operational minimum is not allowed
                if splits + 1 > policy.max_splits:
                    continue  # hard cap on split operations per plan
                splits += 1
        takes.append((cand, take))
        remaining[cand.bay_id] = cap - take
        remaining_need -= take
    return takes


def _evaluate_takes(
    takes: list[tuple[PlanCandidate, float]],
    required_volume_m3: float,
    policy: ConsolidationPolicy,
    rank_index: dict[str, int],
) -> dict[str, Any]:
    filled = sum(take for _, take in takes)
    gap = max(0.0, required_volume_m3 - filled)
    line_count = len(takes)
    splits = sum(1 for cand, take in takes if take < cand.available_volume_m3 - EPS)
    bays = {cand.bay_id for cand, _ in takes}
    legs = max(0, len(bays) - 1)
    handling = (
        policy.base_handling_minutes
        + line_count * policy.per_line_minutes
        + splits * policy.per_split_minutes
        + legs * policy.per_short_haul_minutes
    )
    window_ok = handling <= policy.loading_window_minutes + EPS
    cost = (
        gap * policy.shortfall_penalty_per_m3_cny
        + splits * policy.split_cost_cny
        + line_count * policy.line_cost_cny
        + legs * policy.short_haul_cost_per_leg_cny
        + (0.0 if window_ok else policy.window_violation_penalty_cny)
    )
    signature = tuple((cand.lot_id, round(take, 4)) for cand, take in takes)
    return {
        "takes": takes,
        "filled": filled,
        "gap": gap,
        "line_count": line_count,
        "splits": splits,
        "bay_count": len(bays),
        "short_haul_legs": legs,
        "handling_minutes": handling,
        "window_feasible": window_ok,
        "cost": cost,
        "rank_sum": sum(rank_index[cand.lot_id] for cand, _ in takes),
        "signature": signature,
    }


def _selection_key(metrics: dict[str, Any]) -> tuple[Any, ...]:
    return (
        round(metrics["cost"], 6),
        -round(metrics["filled"], 6),
        metrics["splits"],
        metrics["line_count"],
        metrics["rank_sum"],
        metrics["signature"],
    )


def optimize_consolidation(
    candidates: list[PlanCandidate],
    required_volume_m3: float,
    bay_capacity_m3: dict[str, float],
    bay_preoccupied_m3: dict[str, float],
    policy: ConsolidationPolicy,
) -> dict[str, Any]:
    """Exhaustively arbitrate split/consolidation trade-offs and return the min-cost plan metrics."""
    ranked = rank_candidates(candidates)[: max(1, policy.max_plan_candidates)]
    rank_index = {cand.lot_id: idx for idx, cand in enumerate(ranked)}
    bay_remaining = {
        bay_id: max(0.0, cap - bay_preoccupied_m3.get(bay_id, 0.0))
        for bay_id, cap in bay_capacity_m3.items()
    }

    best: dict[str, Any] | None = None
    subset_count = 1 << len(ranked)
    for mask in range(1, subset_count):
        subset = [ranked[idx] for idx in range(len(ranked)) if (mask >> idx) & 1]
        for mode in ("exact", "whole"):
            takes = _allocate_subset(subset, mode, required_volume_m3, bay_remaining, policy)
            if not takes:
                continue
            metrics = _evaluate_takes(takes, required_volume_m3, policy, rank_index)
            if best is None or _selection_key(metrics) < _selection_key(best):
                best = metrics

    if best is None:
        return {
            "takes": [],
            "filled": 0.0,
            "gap": max(0.0, required_volume_m3),
            "line_count": 0,
            "splits": 0,
            "bay_count": 0,
            "short_haul_legs": 0,
            "handling_minutes": 0.0,
            "window_feasible": True,
            "cost": max(0.0, required_volume_m3) * policy.shortfall_penalty_per_m3_cny,
            "rank_sum": 0,
            "signature": (),
        }
    return best


def build_bay_ledgers(
    plan_lines: tuple[AllocationLine, ...],
    bay_capacity_m3: dict[str, float],
    bay_preoccupied_m3: dict[str, float],
) -> tuple[BayHoistingLedger, ...]:
    plan_by_bay: dict[str, float] = {}
    for line in plan_lines:
        plan_by_bay[line.bay_id] = plan_by_bay.get(line.bay_id, 0.0) + line.allocated_volume_m3
    ledgers: list[BayHoistingLedger] = []
    for bay_id in sorted(plan_by_bay):
        capacity = bay_capacity_m3.get(bay_id, 0.0)
        pre = bay_preoccupied_m3.get(bay_id, 0.0)
        held = plan_by_bay[bay_id]
        ledgers.append(
            BayHoistingLedger(
                bay_id=bay_id,
                dispatch_capacity_m3=capacity,
                pre_existing_hold_m3=pre,
                this_plan_hold_m3=held,
                remaining_after_m3=max(0.0, capacity - pre - held),
            )
        )
    return tuple(ledgers)


def compute_plan_id(query_signature: str, state_digest: str, lines: tuple[AllocationLine, ...]) -> str:
    lines_sig = ";".join(f"{line.lot_id}:{line.allocated_volume_m3:.4f}" for line in lines)
    raw = f"{query_signature}|{state_digest}|{lines_sig}"
    return f"PLN-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]}"


def build_cost_breakdown(metrics: dict[str, Any], policy: ConsolidationPolicy) -> dict[str, float]:
    return {
        "shortfall_penalty": metrics["gap"] * policy.shortfall_penalty_per_m3_cny,
        "split_cost": metrics["splits"] * policy.split_cost_cny,
        "hoisting_line_cost": metrics["line_count"] * policy.line_cost_cny,
        "short_haul_cost": metrics["short_haul_legs"] * policy.short_haul_cost_per_leg_cny,
        "window_violation_penalty": 0.0 if metrics["window_feasible"] else policy.window_violation_penalty_cny,
    }
