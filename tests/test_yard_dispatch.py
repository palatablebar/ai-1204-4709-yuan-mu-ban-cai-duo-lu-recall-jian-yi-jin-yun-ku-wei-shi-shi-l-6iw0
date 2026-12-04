"""Dedicated unit tests for M4 yard_dispatch covering bay freeze gating and TRAP-42 PiT features."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.core.yard_vault import YardVault, load_policy
from timber_lot_recall.lumber_parser.service import LumberParserService
from timber_lot_recall.quarantine_block.service import QuarantineBlockService
from timber_lot_recall.yard_dispatch.service import YardDispatchService


class TestYardDispatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = YardVault(Path(self._tmp.name) / "vault.sqlite3")
        self.vault.seed_from_sample_dir()
        self.parser = LumberParserService()
        self.quarantine = QuarantineBlockService(vault=self.vault, policy=load_policy())
        self.dispatch = YardDispatchService(vault=self.vault)
        self.lots = self.parser.normalize_lots(self.vault.list_timber_lots())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_frozen_bay_hard_rejects_lot(self) -> None:
        query = self.parser.parse_query("美国白蜡木 需求20方", "2026-11-15T10:00:00Z")
        ash_lot = [lot for lot in self.lots if lot.lot_id == "LOT-US-ASH-008"]
        # Pass empty verdicts to isolate frozen-bay gate
        summary = self.dispatch.filter_and_assemble(query=query, lots=ash_lot, verdicts_by_lot={})
        self.assertEqual(summary.eligible_candidates, ())
        self.assertEqual(summary.rejection_counts.get("YARD_BAY_FROZEN"), 1)

    def test_capacity_and_volume_hard_gating(self) -> None:
        query = self.parser.parse_query("辐射松 需求9999方", "2026-11-15T10:00:00Z")
        rad_lots = [lot for lot in self.lots if lot.species_latin == "Pinus radiata"]
        summary = self.dispatch.filter_and_assemble(query=query, lots=rad_lots, verdicts_by_lot={})
        self.assertEqual(summary.eligible_candidates, ())
        self.assertEqual(summary.rejection_counts.get("INSUFFICIENT_LOT_VOLUME"), len(rad_lots))

    def test_trap42_pit_features_immune_to_future_telemetry_mutations(self) -> None:
        """TRAP-42: Mutating or inserting telemetry after query_ts never changes PiT feature values."""
        query = self.parser.parse_query("辐射松 需求40方", "2026-11-15T10:00:00Z")
        lot = [l for l in self.lots if l.lot_id == "LOT-NZ-RAD-002"]
        before = self.dispatch.filter_and_assemble(query=query, lots=lot, verdicts_by_lot={})
        feat_before = before.eligible_candidates[0].pit_features

        # Inject massive future failures & clicks strictly after query_ts
        for idx in range(1, 6):
            self.vault.add_telemetry_event(
                {
                    "event_id": f"EV-FUTURE-POISON-{idx}",
                    "lot_id": "LOT-NZ-RAD-002",
                    "event_ts": f"2026-11-2{idx}T08:00:00Z",
                    "event_type": "DISPATCH_FAIL",
                    "position": 1,
                    "value": 1.0,
                }
            )
        after = self.dispatch.filter_and_assemble(query=query, lots=lot, verdicts_by_lot={})
        feat_after = after.eligible_candidates[0].pit_features

        self.assertEqual(feat_before.dispatch_ok, feat_after.dispatch_ok)
        self.assertEqual(feat_before.dispatch_fail, feat_after.dispatch_fail)
        self.assertAlmostEqual(feat_before.pit_dispatch_rate, feat_after.pit_dispatch_rate, places=12)
        self.assertAlmostEqual(feat_before.pit_ctr, feat_after.pit_ctr, places=12)

    def test_trap42_explicit_future_events_dropped_in_memory(self) -> None:
        """TRAP-42: Direct future events supplied in memory are filtered out and counted as ignored."""
        query = self.parser.parse_query("辐射松 需求40方", "2026-11-15T10:00:00Z")
        lot = [l for l in self.lots if l.lot_id == "LOT-NZ-RAD-002"]
        mixed_events = [
            {"event_id": "P1", "lot_id": "LOT-NZ-RAD-002", "event_ts_epoch": query.query_ts_epoch - 3600, "event_type": "DISPATCH_OK", "position": 4},
            {"event_id": "F1", "lot_id": "LOT-NZ-RAD-002", "event_ts_epoch": query.query_ts_epoch + 1, "event_type": "DISPATCH_FAIL", "position": 4},
        ]
        summary = self.dispatch.filter_and_assemble(
            query=query, lots=lot, verdicts_by_lot={}, explicit_telemetry=mixed_events
        )
        feat = summary.eligible_candidates[0].pit_features
        self.assertEqual(feat.dispatch_ok, 1)
        self.assertEqual(feat.dispatch_fail, 0)
        self.assertEqual(feat.ignored_future_events, 1)

    def test_fumigation_hold_passes_ready_bay_and_blocks_unready_bay(self) -> None:
        query = self.parser.parse_query("欧洲云杉 需求30方", "2026-11-15T10:00:00Z")
        spruce = [l for l in self.lots if l.lot_id == "LOT-DE-SPR-003"]
        q_report = self.quarantine.evaluate_lots(spruce, query.query_ts_epoch)
        # TC-A04 has fumigation_chamber_ready=True
        summary = self.dispatch.filter_and_assemble(query=query, lots=spruce, verdicts_by_lot=q_report.verdicts)
        self.assertEqual(len(summary.eligible_candidates), 1)
        self.assertEqual(summary.eligible_candidates[0].quarantine_action, "FUMIGATION_HOLD")

    def test_freeze_bay_increments_yard_revision_and_blocks_subsequent_dispatch(self) -> None:
        snap_before = self.vault.get_state_snapshot()
        snap_after, _ = self.dispatch.freeze_bay("LS-C07", reason="门机检修停运", frozen=True)
        self.assertEqual(snap_after.yard_revision, snap_before.yard_revision + 1)
        self.assertNotEqual(snap_after.state_digest, snap_before.state_digest)

        query = self.parser.parse_query("辐射松 需求40方", "2026-11-15T10:00:00Z")
        ls_lot = [l for l in self.lots if l.lot_id == "LOT-NZ-RAD-002"]
        summary = self.dispatch.filter_and_assemble(query=query, lots=ls_lot, verdicts_by_lot={})
        self.assertEqual(summary.rejection_counts.get("YARD_BAY_FROZEN"), 1)


if __name__ == "__main__":
    unittest.main()
