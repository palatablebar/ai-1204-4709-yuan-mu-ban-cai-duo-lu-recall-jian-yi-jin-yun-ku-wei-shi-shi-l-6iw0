"""Dedicated unit tests for M7 timber_audit covering attrition attribution, vouchers, and TRAP-43."""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.core.yard_vault import YardVault
from timber_lot_recall.lot_diversifier.contracts import DiversifiedLotItem, DiversifiedRecallResult
from timber_lot_recall.lumber_parser.service import LumberParserService
from timber_lot_recall.quarantine_block.contracts import QuarantineBatchReport, QuarantineVerdict
from timber_lot_recall.timber_audit.service import TimberAuditService
from timber_lot_recall.vector_bm25_mix.contracts import ChannelScores, HybridRecallBatch, HybridRecallHit
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary


class TestTimberAudit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = YardVault(Path(self._tmp.name) / "vault.sqlite3")
        self.parser = LumberParserService()
        self.audit = TimberAuditService(vault=self.vault)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap43_empty_relevant_ground_truth_metrics_avoid_zero_division(self) -> None:
        """TRAP-43: Empty ground-truth set returns NO_RELEVANT_GROUND_TRUTH with finite 0.0 metrics."""
        metrics = self.audit.evaluate_ranking(["LOT-1", "LOT-2"], [], k=5)
        self.assertEqual(metrics.evaluation_status, "NO_RELEVANT_GROUND_TRUTH")
        self.assertEqual(metrics.precision_at_k, 0.0)
        self.assertEqual(metrics.recall_at_k, 0.0)
        self.assertEqual(metrics.ndcg_at_k, 0.0)
        self.assertEqual(metrics.mrr, 0.0)
        self.assertTrue(all(math.isfinite(x) for x in (metrics.precision_at_k, metrics.recall_at_k, metrics.ndcg_at_k, metrics.mrr)))

    def test_trap43_empty_prediction_with_nonempty_ground_truth(self) -> None:
        """TRAP-43: Empty released lot list with non-empty ground truth returns EMPTY_PREDICTION safely."""
        metrics = self.audit.evaluate_ranking([], ["LOT-1"], k=5)
        self.assertEqual(metrics.evaluation_status, "EMPTY_PREDICTION")
        self.assertEqual(metrics.precision_at_k, 0.0)
        self.assertEqual(metrics.recall_at_k, 0.0)
        self.assertEqual(metrics.ndcg_at_k, 0.0)

    def test_standard_ranking_metrics_exact_values(self) -> None:
        metrics = self.audit.evaluate_ranking(["LOT-A", "LOT-B", "LOT-C"], ["LOT-B", "LOT-D"], k=3)
        self.assertEqual(metrics.evaluation_status, "EVALUATED")
        self.assertAlmostEqual(metrics.precision_at_k, 1.0 / 3.0, places=6)
        self.assertAlmostEqual(metrics.recall_at_k, 0.5, places=6)
        self.assertAlmostEqual(metrics.mrr, 0.5, places=6)
        self.assertGreater(metrics.ndcg_at_k, 0.0)

    def test_record_voucher_persists_and_retrieves_from_sqlite_vault(self) -> None:
        query = self.parser.parse_query("辐射松 需求40方", "2026-11-15T10:00:00Z", top_k=3)
        hit = HybridRecallHit(
            lot_id="LOT-1",
            bay_id="LS-C07",
            species_latin="Pinus radiata",
            species_common="辐射松",
            origin_region="NZ-CAN",
            cut_form="ROUND_LOG",
            grade="A-K",
            channels=ChannelScores(2.5, 0.85, 1, 1, 1.0, 1.0, 0.02, 0.9),
        )
        recall_batch = HybridRecallBatch(query.query_id, 12, 1, 1, hits=(hit,))
        q_report = QuarantineBatchReport(
            query_ts_iso=query.query_ts_iso,
            embargo_revision=2,
            verdicts={
                "LOT-1": QuarantineVerdict("LOT-1", False, "EMBARGO", "QRN-1", 95, ("QRN-1",), False, "Blocked")
            },
            blocked_lot_ids=("LOT-1",),
            allowed_lot_ids=(),
        )
        dispatch_sum = DispatchFilterSummary(
            query_ts_epoch=query.query_ts_epoch,
            yard_revision=1,
            eligible_candidates=(),
            rejected_reasons={"LOT-1": "QUARANTINE_EMBARGO:QRN-1"},
            rejection_counts={"QUARANTINE_EMBARGO": 1},
        )
        div_res = DiversifiedRecallResult(
            query_id=query.query_id,
            query_signature=query.query_signature,
            status_code="EMPTY_ALL_QUARANTINED",
            state_digest="abc123digest",
            embargo_revision=2,
            yard_revision=1,
            cache_hit=False,
            items=(),
        )

        voucher = self.audit.record_voucher(
            query=query,
            recall_batch=recall_batch,
            quarantine_report=q_report,
            dispatch_summary=dispatch_sum,
            diversified_result=div_res,
            ground_truth_lot_ids=[],
            persist=True,
        )
        loaded = self.audit.get_voucher(voucher.voucher_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["status_code"], "EMPTY_ALL_QUARANTINED")
        self.assertEqual(loaded["blocked_count"], 1)
        self.assertEqual(loaded["funnel"]["quarantine_blocked_lots"], 1)

    def test_voucher_checksum_changes_when_released_lots_change(self) -> None:
        query = self.parser.parse_query("辐射松", "2026-11-15T10:00:00Z", top_k=2)
        recall_batch = HybridRecallBatch(query.query_id, 12, 1, 1, hits=())
        q_report = QuarantineBatchReport(query.query_ts_iso, 1, verdicts={}, allowed_lot_ids=(), blocked_lot_ids=())
        dispatch_sum = DispatchFilterSummary(query.query_ts_epoch, 1)

        item_a = DiversifiedLotItem(
            1, "LOT-A", "TC-A04", "太仓", "Pinus radiata", "辐射松", "NZ-CAN", "ROUND_LOG", "A-K", 100.0, 1100.0, "CLEAR", 0.8, 1.0, 0.8, 0.0
        )
        d1 = DiversifiedRecallResult(query.query_id, query.query_signature, "OK", "dig1", 1, 1, False, items=(item_a,))
        d2 = DiversifiedRecallResult(query.query_id, query.query_signature, "EMPTY_NO_RECALL_HITS", "dig1", 1, 1, False, items=())

        v1 = self.audit.record_voucher(query, recall_batch, q_report, dispatch_sum, d1, persist=False)
        v2 = self.audit.record_voucher(query, recall_batch, q_report, dispatch_sum, d2, persist=False)
        self.assertNotEqual(v1.voucher_checksum, v2.voucher_checksum)

    def test_list_recent_vouchers_respects_limit(self) -> None:
        query = self.parser.parse_query("辐射松", "2026-11-15T10:00:00Z", top_k=2)
        recall_batch = HybridRecallBatch(query.query_id, 10, 0, 0, hits=())
        q_report = QuarantineBatchReport(query.query_ts_iso, 1, verdicts={})
        dispatch_sum = DispatchFilterSummary(query.query_ts_epoch, 1)
        for rev in range(1, 5):
            div = DiversifiedRecallResult(query.query_id, query.query_signature, "OK", f"dig-{rev}", rev, 1, False)
            self.audit.record_voucher(query, recall_batch, q_report, dispatch_sum, div, persist=True)
        recent = self.audit.list_recent_vouchers(limit=2)
        self.assertEqual(len(recent), 2)


if __name__ == "__main__":
    unittest.main()
