"""Service facade for M8 cross_batch_consolidator with hold persistence and reconciliation."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.core.yard_vault import YardVault
from timber_lot_recall.cross_batch_consolidator.consolidation_allocator import (
    build_bay_ledgers,
    build_cost_breakdown,
    compute_plan_id,
    optimize_consolidation,
    plan_status_for,
    rank_candidates,
)
from timber_lot_recall.cross_batch_consolidator.contracts import (
    AllocationLine,
    AllocationPlan,
    ConsolidationPolicy,
    HoldRevocation,
    PlanCandidate,
)
from timber_lot_recall.exposure_debias.contracts import DebiasedRankingBatch
from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery
from timber_lot_recall.quarantine_block.contracts import QuarantineVerdict
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary
from timber_lot_recall.yard_dispatch.service import bay_from_row


class CrossBatchConsolidatorService:
    """Forms cross-batch release plans over shared bay hoisting ledgers and persists holds."""

    def __init__(self, vault: YardVault, policy: dict[str, Any] | None = None) -> None:
        self.vault = vault
        cfg = (policy or {}).get("cross_batch_consolidator", {})
        self.policy = ConsolidationPolicy(
            enabled=bool(cfg.get("enabled", True)),
            max_plan_candidates=int(cfg.get("max_plan_candidates", 8)),
            min_split_volume_m3=float(cfg.get("min_split_volume_m3", 2.0)),
            max_splits=int(cfg.get("max_splits", 4)),
            split_cost_cny=float(cfg.get("split_cost_cny", 260.0)),
            line_cost_cny=float(cfg.get("line_cost_cny", 90.0)),
            short_haul_cost_per_leg_cny=float(cfg.get("short_haul_cost_per_leg_cny", 420.0)),
            shortfall_penalty_per_m3_cny=float(cfg.get("shortfall_penalty_per_m3_cny", 1500.0)),
            loading_window_minutes=float(cfg.get("loading_window_minutes", 240.0)),
            base_handling_minutes=float(cfg.get("base_handling_minutes", 30.0)),
            per_line_minutes=float(cfg.get("per_line_minutes", 25.0)),
            per_split_minutes=float(cfg.get("per_split_minutes", 20.0)),
            per_short_haul_minutes=float(cfg.get("per_short_haul_minutes", 35.0)),
            window_violation_penalty_cny=float(cfg.get("window_violation_penalty_cny", 4000.0)),
            hold_ttl_minutes=float(cfg.get("hold_ttl_minutes", 240.0)),
        )

    def bay_capacity_map(self) -> dict[str, float]:
        return {
            bay.bay_id: bay.dispatch_capacity_m3
            for bay in (bay_from_row(row) for row in self.vault.list_yard_bays())
        }

    def _build_candidates(
        self,
        dispatch_summary: DispatchFilterSummary,
        eligible_debiased: DebiasedRankingBatch,
        pool_debiased: DebiasedRankingBatch | None,
    ) -> list[PlanCandidate]:
        score_by_lot = {c.lot_id: c.composite_logit for c in eligible_debiased.candidates}
        if pool_debiased is not None:
            for cand in pool_debiased.candidates:
                score_by_lot.setdefault(cand.lot_id, cand.composite_logit)
        candidates: list[PlanCandidate] = []
        for cand in dispatch_summary.eligible_candidates:
            candidates.append(
                PlanCandidate(
                    lot_id=cand.lot_id,
                    bay_id=cand.bay_id,
                    available_volume_m3=cand.available_volume_m3,
                    composite_logit=score_by_lot.get(cand.lot_id, 0.0),
                    individually_sufficient=True,
                )
            )
        for cand in dispatch_summary.consolidation_pool:
            candidates.append(
                PlanCandidate(
                    lot_id=cand.lot_id,
                    bay_id=cand.bay_id,
                    available_volume_m3=cand.available_volume_m3,
                    composite_logit=score_by_lot.get(cand.lot_id, 0.0),
                    individually_sufficient=False,
                )
            )
        return rank_candidates(candidates)

    def _finalize_plan(
        self,
        query: ParsedSourcingQuery,
        state_digest: str,
        lines: tuple[AllocationLine, ...],
        bay_capacity: dict[str, float],
        bay_preoccupied: dict[str, float],
        holds_reused: bool,
        rationale: list[str],
    ) -> AllocationPlan:
        allocated = sum(line.allocated_volume_m3 for line in lines)
        gap = max(0.0, query.required_volume_m3 - allocated)
        splits = sum(1 for line in lines if line.is_split)
        bays = {line.bay_id for line in lines}
        legs = max(0, len(bays) - 1)
        handling = (
            self.policy.base_handling_minutes
            + len(lines) * self.policy.per_line_minutes
            + splits * self.policy.per_split_minutes
            + legs * self.policy.per_short_haul_minutes
        ) if lines else 0.0
        window_ok = handling <= self.policy.loading_window_minutes + 1e-9
        metrics = {
            "gap": gap,
            "splits": splits,
            "line_count": len(lines),
            "short_haul_legs": legs,
            "window_feasible": window_ok,
        }
        cost_breakdown = build_cost_breakdown(metrics, self.policy)
        total_cost = sum(cost_breakdown.values())
        status = plan_status_for(query.required_volume_m3, allocated, len(lines))
        plan_id = compute_plan_id(query.query_signature, state_digest, lines)
        # Re-attach deterministic hold ids derived from the plan id.
        lines = tuple(
            AllocationLine(
                rank=line.rank,
                lot_id=line.lot_id,
                bay_id=line.bay_id,
                allocated_volume_m3=line.allocated_volume_m3,
                lot_available_volume_m3=line.lot_available_volume_m3,
                is_split=line.is_split,
                composite_logit=line.composite_logit,
                hold_id=f"HLD-{plan_id[4:]}-{line.rank:02d}",
            )
            for line in lines
        )
        rationale.append(
            "系统裁决成本："
            f"缺口罚 {cost_breakdown['shortfall_penalty']:.0f} + 拆批 {cost_breakdown['split_cost']:.0f}"
            f" + 吊装作业 {cost_breakdown['hoisting_line_cost']:.0f}"
            f" + 短驳 {cost_breakdown['short_haul_cost']:.0f}"
            f" + 窗口罚 {cost_breakdown['window_violation_penalty']:.0f}"
            f" = {total_cost:.0f} 元"
        )
        if not window_ok:
            rationale.append(
                f"装车窗口超限：作业 {handling:.0f} 分钟 > 窗口 {self.policy.loading_window_minutes:.0f} 分钟"
            )
        return AllocationPlan(
            plan_id=plan_id,
            query_id=query.query_id,
            query_signature=query.query_signature,
            state_digest=state_digest,
            plan_status=status,
            required_volume_m3=query.required_volume_m3,
            allocated_total_m3=allocated,
            gap_volume_m3=gap,
            lines=lines,
            splits_used=splits,
            bays_used=len(bays),
            short_haul_legs=legs,
            handling_minutes=handling,
            loading_window_minutes=self.policy.loading_window_minutes,
            window_feasible=window_ok,
            cost_breakdown=cost_breakdown,
            total_cost_cny=total_cost,
            bay_ledgers=build_bay_ledgers(lines, bay_capacity, bay_preoccupied),
            hold_ids=tuple(line.hold_id for line in lines),
            holds_reused=holds_reused,
            rationale=tuple(rationale),
        )

    def consolidate(
        self,
        query: ParsedSourcingQuery,
        dispatch_summary: DispatchFilterSummary,
        eligible_debiased: DebiasedRankingBatch,
        pool_debiased: DebiasedRankingBatch | None = None,
    ) -> AllocationPlan:
        """Form the release plan; reuse existing holds idempotently or optimize and hold anew."""
        snap = self.vault.get_state_snapshot()
        self.vault.sweep_expired_holds(query.query_ts_epoch)
        bay_capacity = self.bay_capacity_map()
        candidates = self._build_candidates(dispatch_summary, eligible_debiased, pool_debiased)
        score_by_lot = {c.lot_id: c.composite_logit for c in candidates}
        avail_by_lot = {c.lot_id: c.available_volume_m3 for c in candidates}

        # Idempotent re-run: identical (query_signature, state_digest) holds are actual
        # occupation records; reuse them instead of occupying hoisting margin twice.
        existing = self.vault.active_holds(
            now_epoch=query.query_ts_epoch,
            query_signature=query.query_signature,
            state_digest=snap.state_digest,
        )
        if existing:
            occupancy = self.vault.bay_hold_volume_map(query.query_ts_epoch)
            own_by_bay: dict[str, float] = {}
            lines: list[AllocationLine] = []
            for hold in sorted(existing, key=lambda h: (int(h["rank_no"]), h["hold_id"])):
                volume = float(hold["volume_m3"])
                own_by_bay[hold["bay_id"]] = own_by_bay.get(hold["bay_id"], 0.0) + volume
                lines.append(
                    AllocationLine(
                        rank=int(hold["rank_no"]),
                        lot_id=str(hold["lot_id"]),
                        bay_id=str(hold["bay_id"]),
                        allocated_volume_m3=volume,
                        lot_available_volume_m3=avail_by_lot.get(hold["lot_id"], volume),
                        is_split=bool(hold["is_split"]),
                        composite_logit=score_by_lot.get(hold["lot_id"], 0.0),
                    )
                )
            pre = {
                bay_id: max(0.0, occupancy.get(bay_id, 0.0) - own_by_bay.get(bay_id, 0.0))
                for bay_id in {h["bay_id"] for h in existing}
            }
            rationale = [
                "命中既有吊装占位（query_signature 与 state_digest 一致），按实际占用复用，未新增占位"
            ]
            return self._finalize_plan(
                query=query,
                state_digest=snap.state_digest,
                lines=tuple(lines),
                bay_capacity=bay_capacity,
                bay_preoccupied=pre,
                holds_reused=True,
                rationale=rationale,
            )

        preoccupied = self.vault.bay_hold_volume_map(query.query_ts_epoch)
        rationale: list[str] = []
        sufficient = [c for c in candidates if c.individually_sufficient]
        if not sufficient:
            rationale.append("单批材积均不足整单，触发跨批合供裁决")
        metrics = optimize_consolidation(
            candidates=candidates,
            required_volume_m3=query.required_volume_m3,
            bay_capacity_m3=bay_capacity,
            bay_preoccupied_m3=preoccupied,
            policy=self.policy,
        )
        takes = metrics["takes"]
        if not takes:
            rationale.append(
                f"无合规批次可供合供，保留全部缺口 {metrics['gap']:.1f} m3"
            )
        else:
            filled = metrics["filled"]
            if metrics["gap"] > 1e-9:
                rationale.append(
                    f"合规批次加总 {filled:.1f} m3 仍不足需求 {query.required_volume_m3:.1f} m3，"
                    f"保留缺口 {metrics['gap']:.1f} m3"
                )
            elif metrics["line_count"] > 1:
                rationale.append(
                    f"跨批合供凑足整单：{metrics['line_count']} 批加总 {filled:.1f} m3，"
                    f"拆批 {metrics['splits']} 次、短驳 {metrics['short_haul_legs']} 次"
                )
            else:
                rationale.append(f"单批直供覆盖需求 {query.required_volume_m3:.1f} m3")

        # Materialize ranked lines; _finalize_plan derives plan id and deterministic hold ids.
        stripped = tuple(
            AllocationLine(
                rank=rank,
                lot_id=cand.lot_id,
                bay_id=cand.bay_id,
                allocated_volume_m3=take,
                lot_available_volume_m3=cand.available_volume_m3,
                is_split=take < cand.available_volume_m3 - 1e-9,
                composite_logit=cand.composite_logit,
            )
            for rank, (cand, take) in enumerate(takes, start=1)
        )
        plan = self._finalize_plan(
            query=query,
            state_digest=snap.state_digest,
            lines=stripped,
            bay_capacity=bay_capacity,
            bay_preoccupied=preoccupied,
            holds_reused=False,
            rationale=rationale,
        )
        if plan.lines:
            expires_at = query.query_ts_epoch + int(self.policy.hold_ttl_minutes * 60)
            self.vault.insert_holds(
                [
                    {
                        "hold_id": line.hold_id,
                        "plan_id": plan.plan_id,
                        "query_signature": query.query_signature,
                        "state_digest": snap.state_digest,
                        "lot_id": line.lot_id,
                        "bay_id": line.bay_id,
                        "rank_no": line.rank,
                        "volume_m3": line.allocated_volume_m3,
                        "is_split": line.is_split,
                        "created_at_epoch": query.query_ts_epoch,
                        "expires_at_epoch": expires_at,
                    }
                    for line in plan.lines
                ]
            )
        return plan

    def reconcile_after_embargo(
        self,
        verdicts_by_lot: dict[str, QuarantineVerdict],
        now_epoch: int,
    ) -> list[HoldRevocation]:
        """Revoke HELD holds whose lots are now blocked; revoked occupation is never restored."""
        revocations: list[HoldRevocation] = []
        held = self.vault.list_holds(status="HELD")
        for hold in held:
            verdict = verdicts_by_lot.get(str(hold["lot_id"]))
            if verdict is None or verdict.allowed:
                continue
            reason = f"QUARANTINE_EMBARGO:{verdict.winning_rule_id}"
            revoked = self.vault.revoke_holds([str(hold["hold_id"])], reason=reason, now_epoch=now_epoch)
            if revoked:
                revocations.append(
                    HoldRevocation(
                        hold_id=str(hold["hold_id"]),
                        plan_id=str(hold["plan_id"]),
                        lot_id=str(hold["lot_id"]),
                        bay_id=str(hold["bay_id"]),
                        volume_m3=float(hold["volume_m3"]),
                        revoke_reason=reason,
                        revoked_at_epoch=int(now_epoch),
                    )
                )
        return revocations

    def reconcile_after_freeze(
        self,
        bay_id: str,
        frozen: bool,
        now_epoch: int,
    ) -> list[HoldRevocation]:
        """Revoke HELD holds occupying a newly frozen bay; unfreeze never restores old holds."""
        if not frozen:
            return []
        held = [
            hold
            for hold in self.vault.list_holds(status="HELD", bay_id=bay_id)
        ]
        if not held:
            return []
        self.vault.revoke_holds(
            [str(h["hold_id"]) for h in held],
            reason=f"YARD_BAY_FROZEN:{bay_id}",
            now_epoch=now_epoch,
        )
        return [
            HoldRevocation(
                hold_id=str(hold["hold_id"]),
                plan_id=str(hold["plan_id"]),
                lot_id=str(hold["lot_id"]),
                bay_id=str(hold["bay_id"]),
                volume_m3=float(hold["volume_m3"]),
                revoke_reason=f"YARD_BAY_FROZEN:{bay_id}",
                revoked_at_epoch=int(now_epoch),
            )
            for hold in held
        ]

    def list_active_holds(self, now_epoch: int) -> list[dict[str, Any]]:
        self.vault.sweep_expired_holds(now_epoch)
        return self.vault.active_holds(now_epoch=now_epoch)

    def bay_occupancy(self, now_epoch: int) -> dict[str, dict[str, float]]:
        self.vault.sweep_expired_holds(now_epoch)
        occupancy = self.vault.bay_hold_volume_map(now_epoch)
        capacity = self.bay_capacity_map()
        return {
            bay_id: {
                "dispatch_capacity_m3": cap,
                "held_m3": occupancy.get(bay_id, 0.0),
                "remaining_m3": max(0.0, cap - occupancy.get(bay_id, 0.0)),
            }
            for bay_id, cap in sorted(capacity.items())
        }
