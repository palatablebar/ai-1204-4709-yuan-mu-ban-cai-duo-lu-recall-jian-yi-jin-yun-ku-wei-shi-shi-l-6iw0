"""Funnel attrition calculator, zero-division-safe ranking evaluator, and voucher builder."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from timber_lot_recall.cross_batch_consolidator.contracts import AllocationPlan
from timber_lot_recall.lot_diversifier.contracts import DiversifiedRecallResult
from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery
from timber_lot_recall.quarantine_block.contracts import QuarantineBatchReport
from timber_lot_recall.timber_audit.contracts import (
    FunnelAttritionReport,
    RankingEvalMetrics,
    TimberReleaseVoucher,
)
from timber_lot_recall.vector_bm25_mix.contracts import HybridRecallBatch
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary


def safe_ratio(numerator: int | float, denominator: int | float) -> float:
    if denominator <= 0:
        return 0.0
    return float(numerator) / float(denominator)


def compute_safe_ranking_metrics(
    released_lot_ids: list[str],
    relevant_lot_ids: list[str] | set[str],
    k: int,
) -> RankingEvalMetrics:
    """Evaluate Precision@K, Recall@K, NDCG@K, and MRR with strict 0/0 empty-set guards."""
    safe_k = max(1, int(k))
    rel_set = {str(lid) for lid in relevant_lot_ids if str(lid).strip()}
    top_pred = list(released_lot_ids[:safe_k])

    if not rel_set:
        return RankingEvalMetrics(
            evaluation_status="NO_RELEVANT_GROUND_TRUTH",
            k=safe_k,
            relevant_count=0,
            released_count=len(top_pred),
            precision_at_k=0.0,
            recall_at_k=0.0,
            ndcg_at_k=0.0,
            mrr=0.0,
        )

    if not top_pred:
        return RankingEvalMetrics(
            evaluation_status="EMPTY_PREDICTION",
            k=safe_k,
            relevant_count=len(rel_set),
            released_count=0,
            precision_at_k=0.0,
            recall_at_k=0.0,
            ndcg_at_k=0.0,
            mrr=0.0,
        )

    hits = 0
    dcg = 0.0
    first_hit_rank: int | None = None
    for idx, lid in enumerate(top_pred, start=1):
        if lid in rel_set:
            hits += 1
            dcg += 1.0 / math.log2(idx + 1.0)
            if first_hit_rank is None:
                first_hit_rank = idx

    ideal_hits = min(len(rel_set), safe_k)
    idcg = sum(1.0 / math.log2(idx + 1.0) for idx in range(1, ideal_hits + 1))

    precision = safe_ratio(hits, len(top_pred))
    recall = safe_ratio(hits, len(rel_set))
    ndcg = safe_ratio(dcg, idcg)
    mrr = safe_ratio(1.0, first_hit_rank) if first_hit_rank is not None else 0.0

    return RankingEvalMetrics(
        evaluation_status="EVALUATED",
        k=safe_k,
        relevant_count=len(rel_set),
        released_count=len(top_pred),
        precision_at_k=precision,
        recall_at_k=recall,
        ndcg_at_k=ndcg,
        mrr=mrr,
    )


def build_funnel_attrition(
    recall_batch: HybridRecallBatch,
    quarantine_report: QuarantineBatchReport,
    dispatch_summary: DispatchFilterSummary,
    diversified_result: DiversifiedRecallResult,
) -> FunnelAttritionReport:
    indexed = recall_batch.total_indexed_lots
    recalled = len(recall_batch.hits)
    q_cleared = len(quarantine_report.allowed_lot_ids)
    q_blocked = len(quarantine_report.blocked_lot_ids)
    d_eligible = len(dispatch_summary.eligible_candidates)
    released = len(diversified_result.items)

    return FunnelAttritionReport(
        indexed_lots=indexed,
        recalled_lots=recalled,
        quarantine_cleared_lots=q_cleared,
        quarantine_blocked_lots=q_blocked,
        dispatch_eligible_lots=d_eligible,
        final_released_lots=released,
        recall_survival_rate=safe_ratio(recalled, indexed),
        quarantine_pass_rate=safe_ratio(q_cleared, recalled),
        dispatch_pass_rate=safe_ratio(d_eligible, q_cleared),
        rejection_breakdown=dict(dispatch_summary.rejection_counts),
    )


def assemble_release_voucher(
    query: ParsedSourcingQuery,
    recall_batch: HybridRecallBatch,
    quarantine_report: QuarantineBatchReport,
    dispatch_summary: DispatchFilterSummary,
    diversified_result: DiversifiedRecallResult,
    ground_truth_lot_ids: list[str] | None = None,
    created_at_iso: str | None = None,
    allocation_plan: AllocationPlan | None = None,
) -> TimberReleaseVoucher:
    funnel = build_funnel_attrition(
        recall_batch=recall_batch,
        quarantine_report=quarantine_report,
        dispatch_summary=dispatch_summary,
        diversified_result=diversified_result,
    )
    released_ids = tuple(item.lot_id for item in diversified_result.items)
    eval_metrics = compute_safe_ranking_metrics(
        released_lot_ids=list(released_ids),
        relevant_lot_ids=ground_truth_lot_ids or [],
        k=query.top_k,
    )

    blocklist: list[dict[str, Any]] = []
    for lid in quarantine_report.blocked_lot_ids:
        verdict = quarantine_report.verdicts[lid]
        blocklist.append(
            {
                "lot_id": lid,
                "action": verdict.action,
                "winning_rule_id": verdict.winning_rule_id,
                "winning_priority": verdict.winning_priority,
                "reason": verdict.reason,
            }
        )

    overlaps = tuple(c.to_dict() for c in quarantine_report.global_overlaps)
    stamp = created_at_iso or query.query_ts_iso
    allocation_dict = allocation_plan.to_dict() if allocation_plan is not None else None
    checksum_payload = {
        "query_id": query.query_id,
        "query_ts_iso": query.query_ts_iso,
        "state_digest": diversified_result.state_digest,
        "status_code": diversified_result.status_code,
        "released_lot_ids": list(released_ids),
        "blocked_lot_ids": list(quarantine_report.blocked_lot_ids),
    }
    if allocation_plan is not None:
        checksum_payload["allocation"] = {
            "plan_id": allocation_plan.plan_id,
            "plan_status": allocation_plan.plan_status,
            "allocated_total_m3": round(allocation_plan.allocated_total_m3, 4),
            "gap_volume_m3": round(allocation_plan.gap_volume_m3, 4),
            "hold_ids": list(allocation_plan.hold_ids),
        }
    checksum = hashlib.sha256(
        json.dumps(checksum_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    voucher_id = f"VCH-{diversified_result.embargo_revision}x{diversified_result.yard_revision}-{checksum[:10]}"

    return TimberReleaseVoucher(
        voucher_id=voucher_id,
        query_id=query.query_id,
        query_ts_iso=query.query_ts_iso,
        created_at_iso=stamp,
        state_digest=diversified_result.state_digest,
        embargo_revision=diversified_result.embargo_revision,
        yard_revision=diversified_result.yard_revision,
        status_code=diversified_result.status_code,
        cache_hit=diversified_result.cache_hit,
        result_count=len(released_ids),
        blocked_count=len(blocklist),
        released_lot_ids=released_ids,
        quarantine_blocklist=tuple(blocklist),
        overlap_conflicts=overlaps,
        funnel=funnel,
        eval_metrics=eval_metrics,
        voucher_checksum=checksum,
        allocation=allocation_dict,
    )
