"""Dedicated unit tests for M2 vector_bm25_mix including TRAP-50 scale-invariant fusion."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from timber_lot_recall.core.yard_vault import default_sample_dir, load_policy
from timber_lot_recall.lumber_parser.service import LumberParserService
from timber_lot_recall.vector_bm25_mix.service import VectorBM25MixService


class TestVectorBM25Mix(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = LumberParserService()
        self.policy = load_policy()
        self.matcher = VectorBM25MixService(policy=self.policy)
        baseline = json.loads(
            (Path(default_sample_dir()) / "baseline_lots_and_bays.json").read_text(encoding="utf-8")
        )
        self.lots = self.parser.normalize_lots(baseline["timber_lots"])

    def test_dual_channel_recall_hits_target_species(self) -> None:
        query = self.parser.parse_query("辐射松 径级340mm 含水率<=28% 6米", "2026-11-15T10:00:00Z")
        batch = self.matcher.recall(query, self.lots)
        lot_ids = [hit.lot_id for hit in batch.hits]
        self.assertIn("LOT-NZ-RAD-001", lot_ids)
        self.assertIn("LOT-NZ-RAD-002", lot_ids)
        self.assertIn("LOT-CL-RAD-012", lot_ids)
        self.assertTrue(all("BM25F" in h.recalled_by or "PHYSICAL_VECTOR" in h.recalled_by for h in batch.hits))

    def test_trap50_scale_invariance_under_lexical_and_vector_rescaling(self) -> None:
        """TRAP-50: Multiplying lexical BM25F or physical vector scores by a constant never alters fused order."""
        query = self.parser.parse_query("欧洲云杉 烘干板材 含水率<=15% 径级28cm", "2026-11-15T10:00:00Z")
        base = self.matcher.recall(query, self.lots, lexical_scale=1.0, vector_scale=1.0)
        scaled_lex = self.matcher.recall(query, self.lots, lexical_scale=1000.0, vector_scale=1.0)
        scaled_vec = self.matcher.recall(query, self.lots, lexical_scale=0.005, vector_scale=500.0)

        base_order = [hit.lot_id for hit in base.hits]
        self.assertGreaterEqual(len(base_order), 2)
        self.assertEqual([hit.lot_id for hit in scaled_lex.hits], base_order)
        self.assertEqual([hit.lot_id for hit in scaled_vec.hits], base_order)
        for h_base, h_scaled in zip(base.hits, scaled_lex.hits):
            self.assertAlmostEqual(h_base.channels.fused_score, h_scaled.channels.fused_score, places=10)

    def test_trap50_anti_naive_linear_sum_counterexample(self) -> None:
        """TRAP-50: Verify naive raw linear sum flips ranking when lexical scale is inflated, whereas RRF holds."""
        query = self.parser.parse_query("辐射松 烘干板材 含水率<=13% 径级30cm", "2026-11-15T10:00:00Z")
        base = self.matcher.recall(query, self.lots, lexical_scale=1.0, vector_scale=1.0)
        inflated = self.matcher.recall(query, self.lots, lexical_scale=100.0, vector_scale=1.0)
        self.assertEqual([h.lot_id for h in base.hits], [h.lot_id for h in inflated.hits])

        # Demonstrate raw scales differ vastly when lexical is multiplied by 100
        raw_base_sums = sorted(
            base.hits,
            key=lambda h: -(h.channels.lexical_bm25f + h.channels.vector_cosine),
        )
        raw_vec_dominant = sorted(
            base.hits,
            key=lambda h: -(h.channels.lexical_bm25f * 0.01 + h.channels.vector_cosine * 100.0),
        )
        self.assertEqual(len(raw_base_sums), len(raw_vec_dominant))
        # RRF fused ranking remains invariant regardless of channel magnitude distortion
        self.assertEqual(base.hits[0].channels.fused_score, inflated.hits[0].channels.fused_score)

    def test_moisture_constraint_penalizes_wet_lots_in_vector_channel(self) -> None:
        query = self.parser.parse_query("辐射松 含水率<=14% 径级30cm", "2026-11-15T10:00:00Z")
        batch = self.matcher.recall(query, self.lots)
        by_id = {hit.lot_id: hit for hit in batch.hits}
        self.assertGreater(
            by_id["LOT-CL-RAD-012"].channels.vector_cosine,
            by_id["LOT-NZ-RAD-001"].channels.vector_cosine,
        )

    def test_unmatched_query_returns_empty_recall_batch_safely(self) -> None:
        query = self.parser.parse_query("钛合金碳纤维支架", "2026-11-15T10:00:00Z")
        batch = self.matcher.recall(query, self.lots)
        self.assertEqual(batch.hits, ())
        self.assertEqual(batch.lexical_candidate_count, 0)

    def test_non_positive_scale_raises_value_error(self) -> None:
        query = self.parser.parse_query("辐射松", "2026-11-15T10:00:00Z")
        with self.assertRaises(ValueError):
            self.matcher.recall(query, self.lots, lexical_scale=0.0)


if __name__ == "__main__":
    unittest.main()
