"""Dedicated unit tests for M6 lot_diversifier covering sliding-window rerank, TRAP-43, and TRAP-54."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.core.yard_vault import YardVault, load_policy
from timber_lot_recall.exposure_debias.contracts import (
    DebiasedLotCandidate,
    DebiasedRankingBatch,
)
from timber_lot_recall.lot_diversifier.service import LotDiversifierService
from timber_lot_recall.lumber_parser.service import LumberParserService


def _cand(lot_id: str, origin: str, species: str, grade: str, logit: float) -> DebiasedLotCandidate:
    return DebiasedLotCandidate(
        lot_id=lot_id,
        bay_id="TC-A04",
        port_name="太仓堆场",
        species_latin=species,
        species_common=species,
        origin_region=origin,
        cut_form="ROUND_LOG",
        grade=grade,
        available_volume_m3=100.0,
        unit_price_cny=1100.0,
        quarantine_action="CLEAR",
        fusion_score=logit,
        pit_dispatch_rate=0.9,
        raw_pit_ctr=0.3,
        exposure_propensity=0.7,
        ips_weight=1.4,
        debiased_ctr=0.35,
        bay_readiness_score=0.85,
        composite_logit=logit,
        selection_probability=0.25,
    )


class TestLotDiversifier(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = YardVault(Path(self._tmp.name) / "vault.sqlite3")
        self.vault.seed_from_sample_dir()
        self.parser = LumberParserService()
        self.service = LotDiversifierService(vault=self.vault, policy=load_policy())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sliding_window_prevents_consecutive_same_origin_dominance(self) -> None:
        query = self.parser.parse_query("辐射松 需求30方", "2026-11-15T10:00:00Z", top_k=4)
        cands = (
            _cand("LOT-1", "NZ-CAN", "Pinus radiata", "A-K", 0.95),
            _cand("LOT-2", "NZ-CAN", "Pinus radiata", "A-K", 0.93),
            _cand("LOT-3", "CL-BI", "Pinus radiata", "A-1", 0.88),
            _cand("LOT-4", "FI-KA", "Picea abies", "B-1", 0.82),
        )
        batch = DebiasedRankingBatch(query_id=query.query_id, candidates=cands, probability_sum=1.0)
        res = self.service.diversify_and_cache(query, batch, recalled_count=4, rejection_counts={}, use_cache=False)

        top3_origins = [item.origin_region for item in res.items[:3]]
        self.assertEqual(len(set(top3_origins)), 3)
        self.assertEqual(res.items[0].lot_id, "LOT-1")
        self.assertEqual(res.items[1].lot_id, "LOT-3")
        self.assertEqual(res.items[2].lot_id, "LOT-4")
        self.assertGreater(res.origin_entropy, 0.9)

    def test_trap43_empty_all_quarantined_status_code(self) -> None:
        """TRAP-43: All recalled lots blocked by quarantine returns EMPTY_ALL_QUARANTINED without 0/0 error."""
        query = self.parser.parse_query("美国白蜡木", "2026-11-15T10:00:00Z", top_k=5)
        empty_batch = DebiasedRankingBatch(query_id=query.query_id, candidates=())
        res = self.service.diversify_and_cache(
            query,
            empty_batch,
            recalled_count=2,
            rejection_counts={"QUARANTINE_EMBARGO": 2},
            use_cache=False,
        )
        self.assertEqual(res.status_code, "EMPTY_ALL_QUARANTINED")
        self.assertEqual(res.items, ())
        self.assertEqual(res.origin_entropy, 0.0)

    def test_trap43_empty_all_bays_frozen_and_no_recall_statuses(self) -> None:
        """TRAP-43: Distinguish EMPTY_ALL_BAYS_FROZEN and EMPTY_NO_RECALL_HITS explicitly."""
        query = self.parser.parse_query("辐射松", "2026-11-15T10:00:00Z", top_k=5)
        empty_batch = DebiasedRankingBatch(query_id=query.query_id, candidates=())

        frozen_res = self.service.diversify_and_cache(
            query,
            empty_batch,
            recalled_count=3,
            rejection_counts={"YARD_BAY_FROZEN": 3},
            use_cache=False,
        )
        self.assertEqual(frozen_res.status_code, "EMPTY_ALL_BAYS_FROZEN")

        no_hit_res = self.service.diversify_and_cache(
            query,
            empty_batch,
            recalled_count=0,
            rejection_counts={},
            use_cache=False,
        )
        self.assertEqual(no_hit_res.status_code, "EMPTY_NO_RECALL_HITS")

    def test_trap54_embargo_revision_change_auto_invalidates_recall_cache(self) -> None:
        """TRAP-54: Issuing a new quarantine embargo automatically invalidates cached recall results."""
        query = self.parser.parse_query("辐射松 需求40方", "2026-11-15T10:00:00Z", top_k=3)
        cands = (_cand("LOT-NZ-RAD-002", "NZ-CAN", "Pinus radiata", "A-K", 0.90),)
        batch = DebiasedRankingBatch(query_id=query.query_id, candidates=cands, probability_sum=1.0)

        first = self.service.diversify_and_cache(query, batch, recalled_count=1, rejection_counts={}, use_cache=True)
        self.assertFalse(first.cache_hit)

        second = self.service.lookup_cached_result(query)
        self.assertIsNotNone(second)
        assert second is not None
        self.assertTrue(second.cache_hit)

        # Mutate embargo state in SQLite vault
        snap, invalidated = self.vault.upsert_quarantine_rule(
            {
                "rule_id": "QRN-TEST-INV-1",
                "version": 2,
                "species_pattern": "Pinus radiata",
                "origin_pattern": "NZ-CAN",
                "cut_form_pattern": "*",
                "action": "EMBARGO",
                "priority": 99,
                "effective_start": "2026-11-14T00:00:00Z",
                "effective_end": "2026-11-30T00:00:00Z",
            }
        )
        self.assertGreaterEqual(invalidated, 1)
        self.assertNotEqual(snap.state_digest, first.state_digest)
        self.assertIsNone(self.service.lookup_cached_result(query))

    def test_trap54_bay_freeze_change_auto_invalidates_recall_cache(self) -> None:
        """TRAP-54: Freezing a yard bay bumps yard_revision and invalidates stale recall cache."""
        query = self.parser.parse_query("樟子松 需求20方", "2026-11-15T10:00:00Z", top_k=2)
        cands = (_cand("LOT-RU-SYL-004", "RU-IRK", "Pinus sylvestris", "FAS", 0.88),)
        batch = DebiasedRankingBatch(query_id=query.query_id, candidates=cands, probability_sum=1.0)
        self.service.diversify_and_cache(query, batch, recalled_count=1, rejection_counts={}, use_cache=True)
        self.assertIsNotNone(self.service.lookup_cached_result(query))

        _, invalidated = self.vault.set_bay_freeze("MZL-D02", frozen=True, reason="口岸轨道封锁")
        self.assertGreaterEqual(invalidated, 1)
        self.assertIsNone(self.service.lookup_cached_result(query))

    def test_fallback_penalty_allows_all_same_origin_candidates_when_no_alternatives_exist(self) -> None:
        query = self.parser.parse_query("辐射松", "2026-11-15T10:00:00Z", top_k=2)
        cands = (
            _cand("LOT-A", "NZ-CAN", "Pinus radiata", "A-K", 0.90),
            _cand("LOT-B", "NZ-CAN", "Pinus radiata", "A-K", 0.85),
        )
        batch = DebiasedRankingBatch(query_id=query.query_id, candidates=cands, probability_sum=1.0)
        res = self.service.diversify_and_cache(query, batch, recalled_count=2, rejection_counts={}, use_cache=False)
        self.assertEqual(len(res.items), 2)
        self.assertGreater(res.items[1].diversity_penalty_applied, 0.0)


if __name__ == "__main__":
    unittest.main()
