"""Public contracts for timber recall attrition attribution, ranking metrics, and audit vouchers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FunnelAttritionReport:
    """Stage-by-stage lot count and attrition attribution across the recall-to-dispatch funnel."""

    indexed_lots: int
    recalled_lots: int
    quarantine_cleared_lots: int
    quarantine_blocked_lots: int
    dispatch_eligible_lots: int
    final_released_lots: int
    recall_survival_rate: float
    quarantine_pass_rate: float
    dispatch_pass_rate: float
    rejection_breakdown: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "indexed_lots": self.indexed_lots,
            "recalled_lots": self.recalled_lots,
            "quarantine_cleared_lots": self.quarantine_cleared_lots,
            "quarantine_blocked_lots": self.quarantine_blocked_lots,
            "dispatch_eligible_lots": self.dispatch_eligible_lots,
            "final_released_lots": self.final_released_lots,
            "recall_survival_rate": round(self.recall_survival_rate, 6),
            "quarantine_pass_rate": round(self.quarantine_pass_rate, 6),
            "dispatch_pass_rate": round(self.dispatch_pass_rate, 6),
            "rejection_breakdown": dict(self.rejection_breakdown),
        }


@dataclass(frozen=True)
class RankingEvalMetrics:
    """Zero-division-safe ranking evaluation metrics with explicit status for empty ground truth."""

    evaluation_status: str
    k: int
    relevant_count: int
    released_count: int
    precision_at_k: float
    recall_at_k: float
    ndcg_at_k: float
    mrr: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "evaluation_status": self.evaluation_status,
            "k": self.k,
            "relevant_count": self.relevant_count,
            "released_count": self.released_count,
            "precision_at_k": round(self.precision_at_k, 6),
            "recall_at_k": round(self.recall_at_k, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "mrr": round(self.mrr, 6),
        }


@dataclass(frozen=True)
class TimberReleaseVoucher:
    """Tamper-evident release voucher documenting released timber lots and quarantine blocks."""

    voucher_id: str
    query_id: str
    query_ts_iso: str
    created_at_iso: str
    state_digest: str
    embargo_revision: int
    yard_revision: int
    status_code: str
    cache_hit: bool
    result_count: int
    blocked_count: int
    released_lot_ids: tuple[str, ...]
    quarantine_blocklist: tuple[dict[str, Any], ...]
    overlap_conflicts: tuple[dict[str, Any], ...]
    funnel: FunnelAttritionReport
    eval_metrics: RankingEvalMetrics
    voucher_checksum: str
    allocation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "voucher_id": self.voucher_id,
            "query_id": self.query_id,
            "query_ts_iso": self.query_ts_iso,
            "created_at_iso": self.created_at_iso,
            "state_digest": self.state_digest,
            "embargo_revision": self.embargo_revision,
            "yard_revision": self.yard_revision,
            "status_code": self.status_code,
            "cache_hit": self.cache_hit,
            "result_count": self.result_count,
            "blocked_count": self.blocked_count,
            "released_lot_ids": list(self.released_lot_ids),
            "quarantine_blocklist": list(self.quarantine_blocklist),
            "overlap_conflicts": list(self.overlap_conflicts),
            "funnel": self.funnel.to_dict(),
            "eval_metrics": self.eval_metrics.to_dict(),
            "voucher_checksum": self.voucher_checksum,
            "allocation": self.allocation,
        }
