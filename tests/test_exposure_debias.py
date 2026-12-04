"""Dedicated unit tests for M5 exposure_debias covering TRAP-31 numerical stability and TRAP-50 IPS."""

from __future__ import annotations

import math
import unittest

from timber_lot_recall.core.yard_vault import load_policy
from timber_lot_recall.exposure_debias.service import ExposureDebiasService
from timber_lot_recall.vector_bm25_mix.contracts import (
    ChannelScores,
    HybridRecallBatch,
    HybridRecallHit,
)
from timber_lot_recall.yard_dispatch.contracts import (
    DispatchCandidate,
    DispatchFilterSummary,
    PointInTimeLotFeatures,
)


def _make_pair(lot_id: str, slot: int, fusion: float, ctr: float) -> tuple[HybridRecallHit, DispatchCandidate]:
    hit = HybridRecallHit(
        lot_id=lot_id,
        bay_id="TC-A04",
        species_latin="Pinus radiata",
        species_common="辐射松",
        origin_region="NZ-CAN",
        cut_form="ROUND_LOG",
        grade="A-K",
        channels=ChannelScores(
            lexical_bm25f=3.0,
            vector_cosine=0.8,
            lexical_rank=1,
            vector_rank=1,
            lexical_quantile=1.0,
            vector_quantile=1.0,
            rrf_score=0.02,
            fused_score=fusion,
        ),
    )
    cand = DispatchCandidate(
        lot_id=lot_id,
        bay_id="TC-A04",
        port_name="太仓堆场",
        species_latin="Pinus radiata",
        species_common="辐射松",
        origin_region="NZ-CAN",
        cut_form="ROUND_LOG",
        grade="A-K",
        available_volume_m3=120.0,
        dispatch_capacity_m3=150.0,
        unit_price_cny=1100.0,
        hall_exposure_slot=slot,
        quarantine_action="CLEAR",
        pit_features=PointInTimeLotFeatures(
            lot_id=lot_id,
            cutoff_ts_epoch=1794736800,
            impressions=20,
            clicks=int(20 * ctr),
            dispatch_ok=5,
            dispatch_fail=0,
            pit_ctr=ctr,
            pit_dispatch_rate=0.92,
            avg_exposure_position=float(slot),
            bay_readiness_score=0.85,
        ),
    )
    return hit, cand


class TestExposureDebias(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ExposureDebiasService(policy=load_policy())

    def test_trap31_extreme_positive_and_negative_logits_softmax_stability(self) -> None:
        """TRAP-31: Extreme logits (+/-1e4, +/-1e12, +/-1e300) yield finite probabilities summing to 1.0."""
        for extreme_logits in ([10000.0, 9999.0, -10000.0], [1e12, 1e12 - 1.5, -1e12]):
            out = self.service.calibrate_logits(extreme_logits, temperature=1.0)
            probs = out["probabilities"]
            self.assertEqual(len(probs), 3)
            self.assertTrue(all(math.isfinite(p) and 0.0 <= p <= 1.0 for p in probs))
            self.assertAlmostEqual(sum(probs), 1.0, places=9)
            self.assertTrue(math.isfinite(out["log_partition"]))
            self.assertTrue(out["numerical_guard_triggered"])
            self.assertGreater(probs[0], probs[1])
            self.assertEqual(probs[2], 0.0)

        huge = self.service.calibrate_logits([1e300, 0.0, -1e300], temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in huge["probabilities"]))
        self.assertAlmostEqual(sum(huge["probabilities"]), 1.0, places=9)
        self.assertEqual(huge["probabilities"][0], 1.0)

    def test_trap31_nan_and_inf_inputs_guarded_without_crash(self) -> None:
        """TRAP-31: NaN/Inf corrupt logits are safely guarded into valid finite distributions."""
        out = self.service.calibrate_logits([float("nan"), 12.0, float("inf"), float("-inf")])
        probs = out["probabilities"]
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertTrue(out["numerical_guard_triggered"])

    def test_trap50_ips_debiasing_lifts_buried_slot_over_top_slot_at_equal_ctr(self) -> None:
        """TRAP-50: Equal raw CTR at lower hall slot (pos=9) earns higher IPS weight & debiased CTR than pos=1."""
        hit_top, cand_top = _make_pair("LOT-TOP", slot=1, fusion=0.72, ctr=0.35)
        hit_low, cand_low = _make_pair("LOT-LOW", slot=9, fusion=0.72, ctr=0.35)

        recall_batch = HybridRecallBatch(
            query_id="Q-IPS",
            total_indexed_lots=2,
            lexical_candidate_count=2,
            vector_candidate_count=2,
            hits=(hit_top, hit_low),
        )
        dispatch_sum = DispatchFilterSummary(
            query_ts_epoch=1794736800,
            yard_revision=1,
            eligible_candidates=(cand_top, cand_low),
        )
        ranked = self.service.score_candidates(recall_batch, dispatch_sum)
        by_id = {c.lot_id: c for c in ranked.candidates}
        self.assertGreater(by_id["LOT-LOW"].ips_weight, by_id["LOT-TOP"].ips_weight)
        self.assertGreater(by_id["LOT-LOW"].debiased_ctr, by_id["LOT-TOP"].debiased_ctr)
        self.assertEqual(ranked.candidates[0].lot_id, "LOT-LOW")

    def test_extreme_logit_scale_in_candidate_scoring_stays_finite(self) -> None:
        """TRAP-31: Scoring candidates with 10000x logit multiplier produces no overflow or NaN."""
        h1, c1 = _make_pair("LOT-A", slot=2, fusion=0.88, ctr=0.40)
        h2, c2 = _make_pair("LOT-B", slot=6, fusion=0.75, ctr=0.30)
        batch = HybridRecallBatch("Q-BIG", 2, 2, 2, hits=(h1, h2))
        ds = DispatchFilterSummary(1794736800, 1, eligible_candidates=(c1, c2))
        ranked = self.service.score_candidates(batch, ds, logit_scale=10000.0)
        self.assertTrue(ranked.numerical_guard_triggered)
        self.assertAlmostEqual(ranked.probability_sum, 1.0, places=9)
        self.assertTrue(all(math.isfinite(c.selection_probability) for c in ranked.candidates))

    def test_empty_dispatch_candidates_returns_safe_zero_batch(self) -> None:
        batch = HybridRecallBatch("Q-EMPTY", 5, 0, 0, hits=())
        ds = DispatchFilterSummary(1794736800, 1, eligible_candidates=())
        ranked = self.service.score_candidates(batch, ds)
        self.assertEqual(ranked.candidates, ())
        self.assertEqual(ranked.probability_sum, 0.0)

    def test_ips_weight_is_clipped_to_max_bound(self) -> None:
        h_deep, c_deep = _make_pair("LOT-DEEP", slot=500, fusion=0.7, ctr=0.4)
        batch = HybridRecallBatch("Q-CLIP", 1, 1, 1, hits=(h_deep,))
        ds = DispatchFilterSummary(1794736800, 1, eligible_candidates=(c_deep,))
        ranked = self.service.score_candidates(batch, ds)
        self.assertLessEqual(ranked.candidates[0].ips_weight, self.service.config.ips_max_weight)


if __name__ == "__main__":
    unittest.main()
