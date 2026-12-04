"""Dedicated unit tests for M3 quarantine_block covering TRAP-19, TRAP-23, and TRAP-25."""

from __future__ import annotations

import itertools
from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.core.yard_vault import YardVault, load_policy, parse_iso_utc
from timber_lot_recall.lumber_parser.service import LumberParserService
from timber_lot_recall.quarantine_block.service import QuarantineBlockService


class TestQuarantineBlock(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = YardVault(Path(self._tmp.name) / "vault.sqlite3")
        self.vault.seed_from_sample_dir()
        self.parser = LumberParserService()
        self.service = QuarantineBlockService(vault=self.vault, policy=load_policy())
        self.lots = {
            lot.lot_id: lot for lot in self.parser.normalize_lots(self.vault.list_timber_lots())
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_trap19_order_invariant_multi_rule_priority_arbitration(self) -> None:
        """TRAP-19: Multi-rule priority arbitration produces identical verdicts under all permutations."""
        rules = self.service.load_rules(active_only=True)
        ts = parse_iso_utc("2026-11-15T10:00:00Z")
        target_lots = [self.lots["LOT-NZ-RAD-001"], self.lots["LOT-US-OAK-006"]]

        baseline = self.service.evaluate_lots(target_lots, ts, explicit_rules=rules)
        self.assertFalse(baseline.verdicts["LOT-NZ-RAD-001"].allowed)
        self.assertEqual(baseline.verdicts["LOT-NZ-RAD-001"].winning_rule_id, "QRN-2026-001")
        # High-priority KD exemption (priority=85) overrides routine US-* embargo (priority=60)
        self.assertTrue(baseline.verdicts["LOT-US-OAK-006"].allowed)
        self.assertEqual(baseline.verdicts["LOT-US-OAK-006"].winning_rule_id, "QRN-2026-004")

        reversed_rules = list(reversed(rules))
        rotated_rules = rules[3:] + rules[:3]
        for perm in (reversed_rules, rotated_rules):
            rep = self.service.evaluate_lots(target_lots, ts, explicit_rules=perm)
            for lid in ("LOT-NZ-RAD-001", "LOT-US-OAK-006"):
                self.assertEqual(rep.verdicts[lid].allowed, baseline.verdicts[lid].allowed)
                self.assertEqual(rep.verdicts[lid].winning_rule_id, baseline.verdicts[lid].winning_rule_id)
                self.assertEqual(rep.verdicts[lid].action, baseline.verdicts[lid].action)

    def test_trap19_same_priority_tie_breaker_is_order_independent(self) -> None:
        """TRAP-19: Equal priority opposing rules resolve deterministically to stricter action regardless of order."""
        same_prio_rules = [
            r for r in self.service.load_rules(active_only=True) if r.rule_id in {"QRN-2026-001", "QRN-2026-002"}
        ]
        # Mutate both into equal priority=80 rules
        from dataclasses import replace

        tied = [replace(r, priority=80) for r in same_prio_rules]
        ts = parse_iso_utc("2026-11-15T10:00:00Z")
        lot = self.lots["LOT-NZ-RAD-001"]
        winners = set()
        for perm in itertools.permutations(tied):
            rep = self.service.evaluate_lots([lot], ts, explicit_rules=list(perm))
            winners.add((rep.verdicts[lot.lot_id].winning_rule_id, rep.verdicts[lot.lot_id].action))
        self.assertEqual(winners, {("QRN-2026-001", "EMBARGO")})

    def test_trap23_half_open_window_exact_boundaries(self) -> None:
        """TRAP-23: Embargo effective window [start, end) blocks at start and lifts at exact end second."""
        lot = self.lots["LOT-NZ-RAD-001"]
        t_before = parse_iso_utc("2026-11-11T23:59:59Z")
        t_start = parse_iso_utc("2026-11-12T00:00:00Z")
        t_last_sec = parse_iso_utc("2026-11-19T23:59:59Z")
        t_release = parse_iso_utc("2026-11-20T00:00:00Z")

        v_before = self.service.evaluate_lots([lot], t_before).verdicts[lot.lot_id]
        v_start = self.service.evaluate_lots([lot], t_start).verdicts[lot.lot_id]
        v_last = self.service.evaluate_lots([lot], t_last_sec).verdicts[lot.lot_id]
        v_release = self.service.evaluate_lots([lot], t_release).verdicts[lot.lot_id]

        self.assertTrue(v_before.allowed)
        self.assertFalse(v_start.allowed)
        self.assertEqual(v_start.winning_rule_id, "QRN-2026-001")
        self.assertFalse(v_last.allowed)
        self.assertTrue(v_release.allowed)
        self.assertEqual(v_release.winning_rule_id, "QRN-2026-002")

    def test_trap25_window_overlap_conflict_detection(self) -> None:
        """TRAP-25: Detect opposing-action effective-window overlaps across rules with intersecting scopes."""
        ts = parse_iso_utc("2026-11-15T10:00:00Z")
        rep = self.service.evaluate_lots([self.lots["LOT-NZ-RAD-001"], self.lots["LOT-US-OAK-006"]], ts)
        pairs = {(c.rule_a_id, c.rule_b_id, c.conflict_type) for c in rep.global_overlaps}
        self.assertIn(("QRN-2026-001", "QRN-2026-002", "OPPOSING_ACTION_CONFLICT"), pairs)
        self.assertIn(("QRN-2026-004", "QRN-2026-005", "OPPOSING_ACTION_CONFLICT"), pairs)

    def test_trap25_adjacent_half_open_windows_do_not_false_positive_overlap(self) -> None:
        """TRAP-25: Adjacent half-open windows [t1, t2) and [t2, t3) share zero seconds and report no conflict."""
        self.service.issue_embargo(
            {
                "rule_id": "QRN-ADJ-01",
                "version": 1,
                "species_pattern": "Larix sibirica",
                "origin_pattern": "RU-KRS",
                "cut_form_pattern": "*",
                "action": "EMBARGO",
                "priority": 75,
                "effective_start": "2026-11-01T00:00:00Z",
                "effective_end": "2026-11-10T00:00:00Z",
            }
        )
        _, _, overlaps = self.service.issue_embargo(
            {
                "rule_id": "QRN-ADJ-02",
                "version": 2,
                "species_pattern": "Larix sibirica",
                "origin_pattern": "RU-KRS",
                "cut_form_pattern": "*",
                "action": "EXEMPT",
                "priority": 80,
                "effective_start": "2026-11-10T00:00:00Z",
                "effective_end": "2026-11-20T00:00:00Z",
            }
        )
        adj_conflicts = [c for c in overlaps if {c.rule_a_id, c.rule_b_id} == {"QRN-ADJ-01", "QRN-ADJ-02"}]
        self.assertEqual(adj_conflicts, [])

    def test_fumigation_hold_flags_chamber_requirement(self) -> None:
        ts = parse_iso_utc("2026-11-15T10:00:00Z")
        verdict = self.service.evaluate_lots([self.lots["LOT-DE-SPR-003"]], ts).verdicts["LOT-DE-SPR-003"]
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.action, "FUMIGATION_HOLD")
        self.assertTrue(verdict.requires_fumigation_chamber)


if __name__ == "__main__":
    unittest.main()
