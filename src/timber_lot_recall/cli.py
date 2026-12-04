"""End-to-end pipeline orchestrator and CLI for timber_lot_recall."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

from timber_lot_recall.core.yard_vault import (
    YardVault,
    default_policy_path,
    default_sample_dir,
    load_policy,
    parse_iso_utc,
)
from timber_lot_recall.cross_batch_consolidator.service import CrossBatchConsolidatorService
from timber_lot_recall.exposure_debias.service import ExposureDebiasService
from timber_lot_recall.lot_diversifier.service import LotDiversifierService
from timber_lot_recall.lumber_parser.service import LumberParserService
from timber_lot_recall.quarantine_block.service import QuarantineBlockService
from timber_lot_recall.timber_audit.service import TimberAuditService
from timber_lot_recall.vector_bm25_mix.service import VectorBM25MixService
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary
from timber_lot_recall.yard_dispatch.service import YardDispatchService


class TimberRecallEngine:
    """Coordinates M1..M7 services over a shared SQLite WAL YardVault."""

    def __init__(
        self,
        db_path: str | Path,
        policy_path: str | Path | None = None,
        sample_dir: str | Path | None = None,
        auto_seed: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.sample_dir = Path(sample_dir) if sample_dir is not None else default_sample_dir()
        self.policy = load_policy(policy_path or default_policy_path())
        self.vault = YardVault(self.db_path)
        if auto_seed and not self.vault.list_timber_lots():
            self.vault.seed_from_sample_dir(self.sample_dir)

        self.parser = LumberParserService()
        self.matcher = VectorBM25MixService(policy=self.policy)
        self.quarantine = QuarantineBlockService(vault=self.vault, policy=self.policy)
        self.dispatch = YardDispatchService(vault=self.vault)
        self.debias = ExposureDebiasService(policy=self.policy)
        self.diversifier = LotDiversifierService(vault=self.vault, policy=self.policy)
        self.audit = TimberAuditService(vault=self.vault)
        self.consolidator = CrossBatchConsolidatorService(vault=self.vault, policy=self.policy)
        self.consolidation_enabled = self.consolidator.policy.enabled

    def execute_recall(
        self,
        raw_query: str,
        query_ts: str | int,
        top_k: int = 5,
        ground_truth_lot_ids: list[str] | None = None,
        use_cache: bool = True,
        lexical_scale: float = 1.0,
        vector_scale: float = 1.0,
        logit_scale: float = 1.0,
    ) -> dict[str, Any]:
        parsed = self.parser.parse_query(raw_query=raw_query, query_ts=query_ts, top_k=top_k)
        lots = self.parser.normalize_lots(self.vault.list_timber_lots())
        recall_batch = self.matcher.recall(
            query=parsed,
            lots=lots,
            lexical_scale=lexical_scale,
            vector_scale=vector_scale,
        )
        lot_map = {lot.lot_id: lot for lot in lots}
        recalled_lots = [lot_map[hit.lot_id] for hit in recall_batch.hits if hit.lot_id in lot_map]
        quarantine_report = self.quarantine.evaluate_lots(
            lots=recalled_lots,
            query_ts_epoch=parsed.query_ts_epoch,
        )
        dispatch_summary = self.dispatch.filter_and_assemble(
            query=parsed,
            lots=recalled_lots,
            verdicts_by_lot=quarantine_report.verdicts,
            include_consolidation_pool=self.consolidation_enabled,
        )

        cached = self.diversifier.lookup_cached_result(parsed) if use_cache else None
        debiased = None
        if cached is not None:
            diversified = cached
            debiased_dict: dict[str, Any] = {
                "query_id": parsed.query_id,
                "served_from_cache": True,
                "candidate_count": len(cached.items),
            }
        else:
            debiased = self.debias.score_candidates(
                recall_batch=recall_batch,
                dispatch_summary=dispatch_summary,
                logit_scale=logit_scale,
            )
            diversified = self.diversifier.diversify_and_cache(
                query=parsed,
                debiased_batch=debiased,
                recalled_count=len(recall_batch.hits),
                rejection_counts=dispatch_summary.rejection_counts,
                use_cache=use_cache,
            )
            debiased_dict = debiased.to_dict()

        allocation_plan = None
        if self.consolidation_enabled:
            eligible_debiased = debiased if debiased is not None else self.debias.score_candidates(
                recall_batch=recall_batch,
                dispatch_summary=dispatch_summary,
                logit_scale=logit_scale,
            )
            pool_debiased = None
            if dispatch_summary.consolidation_pool:
                pool_summary = DispatchFilterSummary(
                    query_ts_epoch=dispatch_summary.query_ts_epoch,
                    yard_revision=dispatch_summary.yard_revision,
                    eligible_candidates=dispatch_summary.consolidation_pool,
                )
                pool_debiased = self.debias.score_candidates(
                    recall_batch=recall_batch,
                    dispatch_summary=pool_summary,
                    logit_scale=logit_scale,
                )
            allocation_plan = self.consolidator.consolidate(
                query=parsed,
                dispatch_summary=dispatch_summary,
                eligible_debiased=eligible_debiased,
                pool_debiased=pool_debiased,
            )

        voucher = self.audit.record_voucher(
            query=parsed,
            recall_batch=recall_batch,
            quarantine_report=quarantine_report,
            dispatch_summary=dispatch_summary,
            diversified_result=diversified,
            ground_truth_lot_ids=ground_truth_lot_ids,
            persist=True,
            allocation_plan=allocation_plan,
        )

        return {
            "parsed_query": parsed.to_dict(),
            "recall_summary": {
                "total_indexed_lots": recall_batch.total_indexed_lots,
                "recalled_count": len(recall_batch.hits),
                "fusion_method": recall_batch.fusion_method,
            },
            "quarantine_summary": {
                "embargo_revision": quarantine_report.embargo_revision,
                "blocked_lot_ids": list(quarantine_report.blocked_lot_ids),
                "allowed_lot_ids": list(quarantine_report.allowed_lot_ids),
                "overlap_conflict_count": len(quarantine_report.global_overlaps),
            },
            "dispatch_summary": {
                "yard_revision": dispatch_summary.yard_revision,
                "eligible_count": len(dispatch_summary.eligible_candidates),
                "rejection_counts": dict(dispatch_summary.rejection_counts),
                "consolidation_pool_count": len(dispatch_summary.consolidation_pool),
            },
            "debiased_summary": debiased_dict,
            "release_result": diversified.to_dict(),
            "allocation": allocation_plan.to_dict() if allocation_plan is not None else None,
            "audit_voucher": voucher.to_dict(),
        }

    def _revoke_embargoed_holds(self, now_epoch: int) -> list[dict[str, Any]]:
        """Re-arbitrate every HELD hold at its own Point-in-Time basis and revoke blocked ones."""
        held = self.vault.list_holds(status="HELD")
        if not held:
            return []
        lots_by_id = {lot.lot_id: lot for lot in self.parser.normalize_lots(self.vault.list_timber_lots())}
        holds_by_pit: dict[int, list[dict[str, Any]]] = {}
        for hold in held:
            holds_by_pit.setdefault(int(hold["created_at_epoch"]), []).append(hold)
        verdicts = {}
        for pit_epoch, pit_holds in holds_by_pit.items():
            pit_lots = [
                lots_by_id[h["lot_id"]] for h in pit_holds if h["lot_id"] in lots_by_id
            ]
            if pit_lots:
                report = self.quarantine.evaluate_lots(lots=pit_lots, query_ts_epoch=pit_epoch)
                verdicts.update(report.verdicts)
        revocations = self.consolidator.reconcile_after_embargo(verdicts, now_epoch=now_epoch)
        return [rev.to_dict() for rev in revocations]

    def issue_embargo(
        self, rule_payload: dict[str, Any], now_epoch: int | None = None
    ) -> dict[str, Any]:
        ts_now = int(
            now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp()
        )
        snap, invalidated, overlaps = self.quarantine.issue_embargo(
            rule_payload=rule_payload,
            now_epoch=now_epoch,
        )
        revoked_holds = self._revoke_embargoed_holds(now_epoch=ts_now)
        return {
            "rule_id": rule_payload["rule_id"],
            "embargo_revision": snap.embargo_revision,
            "yard_revision": snap.yard_revision,
            "state_digest": snap.state_digest,
            "invalidated_cache_entries": invalidated,
            "overlap_conflicts": [c.to_dict() for c in overlaps],
            "revoked_holds": revoked_holds,
        }

    def freeze_bay(
        self, bay_id: str, reason: str, frozen: bool = True, now_epoch: int | None = None
    ) -> dict[str, Any]:
        ts_now = int(
            now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp()
        )
        snap, invalidated = self.dispatch.freeze_bay(
            bay_id=bay_id,
            reason=reason,
            frozen=frozen,
            now_epoch=now_epoch,
        )
        revocations = self.consolidator.reconcile_after_freeze(
            bay_id=bay_id,
            frozen=frozen,
            now_epoch=ts_now,
        )
        return {
            "bay_id": bay_id,
            "frozen": frozen,
            "reason": reason,
            "embargo_revision": snap.embargo_revision,
            "yard_revision": snap.yard_revision,
            "state_digest": snap.state_digest,
            "invalidated_cache_entries": invalidated,
            "revoked_holds": [rev.to_dict() for rev in revocations],
        }

    def run_demo(self) -> dict[str, Any]:
        self.vault.seed_from_sample_dir(self.sample_dir)
        query_text = "辐射松 含水率<=28% 径级340mm 6米 需求50方"
        query_ts = "2026-11-15T10:00:00Z"

        first = self.execute_recall(
            raw_query=query_text,
            query_ts=query_ts,
            top_k=5,
            ground_truth_lot_ids=["LOT-NZ-RAD-002", "LOT-CL-RAD-012"],
            use_cache=True,
        )
        second = self.execute_recall(
            raw_query=query_text,
            query_ts=query_ts,
            top_k=5,
            ground_truth_lot_ids=["LOT-NZ-RAD-002", "LOT-CL-RAD-012"],
            use_cache=True,
        )

        # 120方 only fits LOT-NZ-RAD-002 (180m3), guaranteeing a hoisting hold on it.
        hold_query = self.execute_recall(
            raw_query="辐射松 需求120方",
            query_ts=query_ts,
            top_k=5,
            use_cache=True,
        )

        embargo_pack = json.loads(
            (self.sample_dir / "quarantine_embargo_pack.json").read_text(encoding="utf-8")
        )
        emergency_rule = embargo_pack["emergency_update_embargo"]
        embargo_event = self.issue_embargo(
            emergency_rule,
            now_epoch=parse_iso_utc("2026-11-15T10:05:00Z"),
        )

        after_embargo = self.execute_recall(
            raw_query=query_text,
            query_ts=query_ts,
            top_k=5,
            ground_truth_lot_ids=["LOT-CL-RAD-012"],
            use_cache=True,
        )

        # Cross-batch showcase: no single spruce lot covers 150m3, two compliant lots do.
        cross_batch = self.execute_recall(
            raw_query="欧洲云杉 需求150方",
            query_ts=query_ts,
            top_k=5,
            use_cache=True,
        )
        return {
            "mode": "demo",
            "initial_release": {
                "cache_hit": first["release_result"]["cache_hit"],
                "status_code": first["release_result"]["status_code"],
                "state_digest": first["release_result"]["state_digest"],
                "released_lot_ids": first["audit_voucher"]["released_lot_ids"],
                "blocked_lot_ids": first["quarantine_summary"]["blocked_lot_ids"],
                "voucher_id": first["audit_voucher"]["voucher_id"],
            },
            "cached_repeat": {
                "cache_hit": second["release_result"]["cache_hit"],
                "state_digest": second["release_result"]["state_digest"],
                "released_lot_ids": second["audit_voucher"]["released_lot_ids"],
            },
            "pre_embargo_hold": {
                "query": "辐射松 需求120方",
                "plan_status": hold_query["allocation"]["plan_status"],
                "allocated_total_m3": hold_query["allocation"]["allocated_total_m3"],
                "hold_ids": hold_query["allocation"]["hold_ids"],
                "held_lot_ids": [line["lot_id"] for line in hold_query["allocation"]["lines"]],
            },
            "emergency_embargo_applied": embargo_event,
            "post_embargo_release": {
                "cache_hit": after_embargo["release_result"]["cache_hit"],
                "status_code": after_embargo["release_result"]["status_code"],
                "state_digest": after_embargo["release_result"]["state_digest"],
                "released_lot_ids": after_embargo["audit_voucher"]["released_lot_ids"],
                "blocked_lot_ids": after_embargo["quarantine_summary"]["blocked_lot_ids"],
                "voucher_id": after_embargo["audit_voucher"]["voucher_id"],
                "allocation_plan_status": after_embargo["allocation"]["plan_status"],
            },
            "cross_batch_showcase": {
                "query": "欧洲云杉 需求150方",
                "plan_status": cross_batch["allocation"]["plan_status"],
                "allocated_total_m3": cross_batch["allocation"]["allocated_total_m3"],
                "gap_volume_m3": cross_batch["allocation"]["gap_volume_m3"],
                "splits_used": cross_batch["allocation"]["splits_used"],
                "short_haul_legs": cross_batch["allocation"]["short_haul_legs"],
                "lines": cross_batch["allocation"]["lines"],
                "bay_ledgers": cross_batch["allocation"]["bay_ledgers"],
                "rationale": cross_batch["allocation"]["rationale"],
                "voucher_id": cross_batch["audit_voucher"]["voucher_id"],
            },
            "cache_stats": self.vault.cache_stats(),
        }

    def run_degraded_scenarios(self) -> dict[str, Any]:
        self.vault.seed_from_sample_dir(self.sample_dir)
        scenarios_data = json.loads(
            (self.sample_dir / "degraded_sourcing_queries.json").read_text(encoding="utf-8")
        )
        results: list[dict[str, Any]] = []
        for scn in scenarios_data.get("scenarios", []):
            outcome = self.execute_recall(
                raw_query=scn["raw_query"],
                query_ts=scn["query_ts"],
                top_k=int(scn.get("top_k", 5)),
                ground_truth_lot_ids=scn.get("ground_truth_lot_ids", []),
                use_cache=False,
            )
            results.append(
                {
                    "scenario_id": scn["scenario_id"],
                    "title": scn["title"],
                    "status_code": outcome["release_result"]["status_code"],
                    "released_lot_ids": outcome["audit_voucher"]["released_lot_ids"],
                    "blocked_lot_ids": outcome["quarantine_summary"]["blocked_lot_ids"],
                    "rejection_counts": outcome["dispatch_summary"]["rejection_counts"],
                    "parse_warnings": outcome["parsed_query"]["diagnostics"]["warnings"],
                    "eval_metrics": outcome["audit_voucher"]["eval_metrics"],
                    "overlap_conflict_count": outcome["quarantine_summary"]["overlap_conflict_count"],
                    "allocation_plan_status": (
                        outcome["allocation"]["plan_status"] if outcome["allocation"] else None
                    ),
                    "allocation_gap_m3": (
                        outcome["allocation"]["gap_volume_m3"] if outcome["allocation"] else None
                    ),
                }
            )
        return {
            "mode": "degraded",
            "scenario_count": len(results),
            "scenarios": results,
        }


    def list_hold_ledger(self, now_ts: str | int | None = None) -> dict[str, Any]:
        """Review active hoisting holds and per-bay occupation at a given point in time."""
        if now_ts is None:
            now_epoch = int(datetime.now(timezone.utc).timestamp())
        else:
            now_epoch = parse_iso_utc(now_ts)
        holds = self.consolidator.list_active_holds(now_epoch)
        return {
            "now_epoch": now_epoch,
            "active_hold_count": len(holds),
            "active_holds": holds,
            "bay_occupancy": self.consolidator.bay_occupancy(now_epoch),
        }


def default_db_path() -> Path:
    env_db = os.environ.get("TIMBER_DB_PATH")
    if env_db:
        return Path(env_db)
    return Path.cwd() / "data" / "timber_yard_vault.sqlite3"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="timber-lot-recall",
        description="Timber log & sawn lumber multi-channel recall and quarantine dispatch CLI",
    )
    parser.add_argument("--db", default=str(default_db_path()), help="SQLite WAL vault file path")
    parser.add_argument("--policy", default=str(default_policy_path()), help="Policy JSON path")
    parser.add_argument("--sample-dir", default=str(default_sample_dir()), help="Sample data directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run baseline recall, cache hit, embargo update, and cache invalidation")
    sub.add_parser("degraded", help="Run dirty/degraded scenarios including all-blocked & boundary queries")

    p_recall = sub.add_parser("recall", help="Execute a timber spot-sourcing recall request")
    p_recall.add_argument("--query", required=True, help="Raw timber sourcing query text")
    p_recall.add_argument("--query-ts", default="2026-11-15T10:00:00Z", help="Locked UTC query timestamp")
    p_recall.add_argument("--top-k", type=int, default=5, help="Number of lots to release")
    p_recall.add_argument("--no-cache", action="store_true", help="Bypass recall cache")
    p_recall.add_argument("--ground-truth", default="", help="Comma-separated relevant lot IDs for eval")

    p_embargo = sub.add_parser("issue-embargo", help="Issue or update a quarantine embargo rule")
    p_embargo.add_argument("--rule-id", required=True)
    p_embargo.add_argument("--version", type=int, default=2)
    p_embargo.add_argument("--species", required=True, help="Species Latin name or *")
    p_embargo.add_argument("--origin", required=True, help="Origin region pattern e.g. NZ-CAN or NZ-*")
    p_embargo.add_argument("--cut-form", default="*")
    p_embargo.add_argument("--action", default="EMBARGO", choices=["EMBARGO", "FUMIGATION_HOLD", "INSPECTION_PASS", "EXEMPT"])
    p_embargo.add_argument("--priority", type=int, default=95)
    p_embargo.add_argument("--pest-code", default="QUARANTINE-ALERT")
    p_embargo.add_argument("--start", required=True, help="Half-open start ISO UTC")
    p_embargo.add_argument("--end", required=True, help="Half-open end ISO UTC")
    p_embargo.add_argument("--reason", default="CLI issued quarantine embargo")

    p_freeze = sub.add_parser("freeze-bay", help="Freeze or unfreeze a timber yard storage bay")
    p_freeze.add_argument("--bay-id", required=True)
    p_freeze.add_argument("--reason", default="Operational inspection freeze")
    p_freeze.add_argument("--unfreeze", action="store_true")

    p_audit = sub.add_parser("audit", help="Inspect persisted release audit vouchers")
    p_audit.add_argument("--voucher-id", default="", help="Optional specific voucher ID")
    p_audit.add_argument("--limit", type=int, default=10)

    p_holds = sub.add_parser("holds", help="Inspect active hoisting holds and per-bay occupation")
    p_holds.add_argument("--now-ts", default="", help="Point-in-time ISO UTC (default: wall clock now)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    engine = TimberRecallEngine(
        db_path=args.db,
        policy_path=args.policy,
        sample_dir=args.sample_dir,
        auto_seed=True,
    )

    if args.command == "demo":
        output = engine.run_demo()
    elif args.command == "degraded":
        output = engine.run_degraded_scenarios()
    elif args.command == "recall":
        gt = [item.strip() for item in args.ground_truth.split(",") if item.strip()]
        output = engine.execute_recall(
            raw_query=args.query,
            query_ts=args.query_ts,
            top_k=args.top_k,
            ground_truth_lot_ids=gt,
            use_cache=not args.no_cache,
        )
    elif args.command == "issue-embargo":
        output = engine.issue_embargo(
            {
                "rule_id": args.rule_id,
                "version": args.version,
                "species_pattern": args.species,
                "origin_pattern": args.origin,
                "cut_form_pattern": args.cut_form,
                "action": args.action,
                "priority": args.priority,
                "pest_code": args.pest_code,
                "effective_start": args.start,
                "effective_end": args.end,
                "reason": args.reason,
                "authority": "CLI-OPERATOR",
            }
        )
    elif args.command == "freeze-bay":
        output = engine.freeze_bay(
            bay_id=args.bay_id,
            reason=args.reason,
            frozen=not args.unfreeze,
        )
    elif args.command == "audit":
        if args.voucher_id:
            voucher = engine.audit.get_voucher(args.voucher_id)
            output = {"voucher": voucher, "found": voucher is not None}
        else:
            vouchers = engine.audit.list_recent_vouchers(limit=args.limit)
            output = {"count": len(vouchers), "vouchers": vouchers}
    elif args.command == "holds":
        output = engine.list_hold_ledger(now_ts=args.now_ts or None)
    else:
        parser.error(f"Unsupported command: {args.command}")
        return 2

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
