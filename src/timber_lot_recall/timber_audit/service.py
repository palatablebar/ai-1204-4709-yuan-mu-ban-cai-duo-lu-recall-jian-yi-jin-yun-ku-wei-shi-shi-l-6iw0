"""Service facade for M7 timber_audit."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.core.yard_vault import YardVault
from timber_lot_recall.cross_batch_consolidator.contracts import AllocationPlan
from timber_lot_recall.lot_diversifier.contracts import DiversifiedRecallResult
from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery
from timber_lot_recall.quarantine_block.contracts import QuarantineBatchReport
from timber_lot_recall.timber_audit.contracts import RankingEvalMetrics, TimberReleaseVoucher
from timber_lot_recall.timber_audit.voucher_ledger import (
    assemble_release_voucher,
    compute_safe_ranking_metrics,
)
from timber_lot_recall.vector_bm25_mix.contracts import HybridRecallBatch
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary


class TimberAuditService:
    """Produces and persists tamper-evident timber release vouchers and attribution metrics."""

    def __init__(self, vault: YardVault) -> None:
        self.vault = vault

    def record_voucher(
        self,
        query: ParsedSourcingQuery,
        recall_batch: HybridRecallBatch,
        quarantine_report: QuarantineBatchReport,
        dispatch_summary: DispatchFilterSummary,
        diversified_result: DiversifiedRecallResult,
        ground_truth_lot_ids: list[str] | None = None,
        persist: bool = True,
        allocation_plan: AllocationPlan | None = None,
    ) -> TimberReleaseVoucher:
        voucher = assemble_release_voucher(
            query=query,
            recall_batch=recall_batch,
            quarantine_report=quarantine_report,
            dispatch_summary=dispatch_summary,
            diversified_result=diversified_result,
            ground_truth_lot_ids=ground_truth_lot_ids,
            allocation_plan=allocation_plan,
        )
        if persist:
            self.vault.save_audit_voucher(voucher.to_dict())
        return voucher

    def evaluate_ranking(
        self,
        released_lot_ids: list[str],
        relevant_lot_ids: list[str] | set[str],
        k: int,
    ) -> RankingEvalMetrics:
        return compute_safe_ranking_metrics(
            released_lot_ids=released_lot_ids,
            relevant_lot_ids=relevant_lot_ids,
            k=k,
        )

    def list_recent_vouchers(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.vault.list_audit_vouchers(limit=limit)

    def get_voucher(self, voucher_id: str) -> dict[str, Any] | None:
        return self.vault.get_audit_voucher(voucher_id)
