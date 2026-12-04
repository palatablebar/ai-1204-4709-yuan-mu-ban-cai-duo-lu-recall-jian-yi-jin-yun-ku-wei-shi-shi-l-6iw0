"""End-to-end integration tests: CLI, HTTP dispatch, dirty data degradation, and version propagation."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.cli import TimberRecallEngine, main as cli_main
from timber_lot_recall.server import dispatch_request


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "e2e_vault.sqlite3"
        self.engine = TimberRecallEngine(db_path=self.db_path, auto_seed=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cross_module_embargo_propagation_invalidates_cache_and_updates_audit(self) -> None:
        """TRAP-54 + TRAP-19: Issuing a new embargo propagates across M3->M4->M5->M6->M7."""
        demo = self.engine.run_demo()
        self.assertFalse(demo["initial_release"]["cache_hit"])
        self.assertTrue(demo["cached_repeat"]["cache_hit"])
        self.assertIn("LOT-NZ-RAD-002", demo["initial_release"]["released_lot_ids"])
        self.assertIn("LOT-NZ-RAD-001", demo["initial_release"]["blocked_lot_ids"])

        # After emergency embargo QRN-2026-901 targeting NZ-CAN:
        self.assertGreaterEqual(demo["emergency_embargo_applied"]["invalidated_cache_entries"], 1)
        self.assertFalse(demo["post_embargo_release"]["cache_hit"])
        self.assertNotIn("LOT-NZ-RAD-002", demo["post_embargo_release"]["released_lot_ids"])
        self.assertIn("LOT-NZ-RAD-002", demo["post_embargo_release"]["blocked_lot_ids"])
        self.assertNotEqual(
            demo["initial_release"]["state_digest"],
            demo["post_embargo_release"]["state_digest"],
        )

    def test_bay_freeze_propagation_invalidates_cache_and_blocks_bay_lots(self) -> None:
        """TRAP-54: Freezing LS-C07 via YardDispatchService immediately invalidates cache and drops LS-C07 lots."""
        q = "辐射松 径级340mm 需求40方"
        ts = "2026-11-15T10:00:00Z"
        r1 = self.engine.execute_recall(q, ts, top_k=5, use_cache=True)
        r2 = self.engine.execute_recall(q, ts, top_k=5, use_cache=True)
        self.assertTrue(r2["release_result"]["cache_hit"])
        self.assertIn("LOT-NZ-RAD-002", r1["audit_voucher"]["released_lot_ids"])

        freeze_ev = self.engine.freeze_bay("LS-C07", reason="岚山港三区装车龙门吊故障封库", frozen=True)
        self.assertGreaterEqual(freeze_ev["invalidated_cache_entries"], 1)

        r3 = self.engine.execute_recall(q, ts, top_k=5, use_cache=True)
        self.assertFalse(r3["release_result"]["cache_hit"])
        self.assertNotIn("LOT-NZ-RAD-002", r3["audit_voucher"]["released_lot_ids"])
        self.assertGreaterEqual(r3["dispatch_summary"]["rejection_counts"].get("YARD_BAY_FROZEN", 0), 1)

    def test_degraded_scenarios_cover_all_blocked_boundary_and_dirty_queries(self) -> None:
        """TRAP-23 + TRAP-25 + TRAP-43: Verify degraded scenarios return safe explicit status codes."""
        report = self.engine.run_degraded_scenarios()
        by_id = {scn["scenario_id"]: scn for scn in report["scenarios"]}

        # All-blocked ash query
        self.assertEqual(by_id["SCN-DEGRADED-ALL-EMBARGOED"]["status_code"], "EMPTY_ALL_QUARANTINED")
        self.assertEqual(by_id["SCN-DEGRADED-ALL-EMBARGOED"]["eval_metrics"]["evaluation_status"], "NO_RELEVANT_GROUND_TRUTH")

        # Oak conflict resolution with overlap detection
        self.assertIn("LOT-US-OAK-006", by_id["SCN-CONFLICT-OAK-EXEMPT"]["released_lot_ids"])
        self.assertGreaterEqual(by_id["SCN-CONFLICT-OAK-EXEMPT"]["overlap_conflict_count"], 1)

        # Half-open window exact lifting second releases LOT-NZ-RAD-001
        self.assertIn("LOT-NZ-RAD-001", by_id["SCN-POST-RELEASE-BOUNDARY"]["released_lot_ids"])

        # Dirty fullwidth + 9999m3 extreme volume query degrades cleanly with warnings
        self.assertEqual(by_id["SCN-DIRTY-UNITS-NOISE"]["status_code"], "EMPTY_NO_DISPATCHABLE_LOTS")
        self.assertGreaterEqual(len(by_id["SCN-DIRTY-UNITS-NOISE"]["parse_warnings"]), 1)

    def test_end_to_end_pit_immunity_and_scale_invariance(self) -> None:
        """TRAP-42 + TRAP-50: Future telemetry injection and lexical rescaling leave release list identical."""
        q = "辐射松 含水率<=28% 径级340mm 需求40方"
        ts = "2026-11-15T10:00:00Z"
        base = self.engine.execute_recall(q, ts, top_k=5, use_cache=False)
        rescaled = self.engine.execute_recall(q, ts, top_k=5, use_cache=False, lexical_scale=250.0, vector_scale=0.1)
        self.assertEqual(
            base["audit_voucher"]["released_lot_ids"],
            rescaled["audit_voucher"]["released_lot_ids"],
        )

        self.engine.vault.add_telemetry_event(
            {
                "event_id": "EV-E2E-FUT-999",
                "lot_id": "LOT-NZ-RAD-002",
                "event_ts": "2026-12-01T00:00:00Z",
                "event_type": "DISPATCH_FAIL",
                "position": 1,
                "value": 1.0,
            }
        )
        after_future = self.engine.execute_recall(q, ts, top_k=5, use_cache=False)
        self.assertEqual(
            base["audit_voucher"]["released_lot_ids"],
            after_future["audit_voucher"]["released_lot_ids"],
        )

    def test_http_dispatch_routes_health_recall_embargo_freeze_audit(self) -> None:
        code, health = dispatch_request(self.engine, "GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")

        code, routes = dispatch_request(self.engine, "GET", "/routes")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(routes["routes"]), 8)

        code, rec = dispatch_request(
            self.engine,
            "POST",
            "/api/recall",
            body={"query": "北美白橡 FAS 烘干板材 需求30方", "query_ts": "2026-11-15T10:00:00Z", "top_k": 4},
        )
        self.assertEqual(code, 200)
        voucher_id = rec["audit_voucher"]["voucher_id"]

        code, fetched = dispatch_request(self.engine, "GET", f"/api/audit/vouchers/{voucher_id}")
        self.assertEqual(code, 200)
        self.assertEqual(fetched["voucher"]["voucher_id"], voucher_id)

        code, freeze_res = dispatch_request(
            self.engine,
            "POST",
            "/api/bays/freeze",
            body={"bay_id": "ZJG-B12", "reason": "保税库盘点", "frozen": True},
        )
        self.assertEqual(code, 200)
        self.assertTrue(freeze_res["frozen"])

    def test_http_dispatch_error_handling(self) -> None:
        code, body = dispatch_request(self.engine, "POST", "/api/embargoes", body={"rule_id": "BAD"})
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "missing_fields")

        code, body = dispatch_request(self.engine, "GET", "/api/unknown")
        self.assertEqual(code, 404)

    def test_cli_subcommands_demo_recall_freeze_audit(self) -> None:
        db_str = str(Path(self._tmp.name) / "cli_vault.sqlite3")
        for argv in (
            ["--db", db_str, "demo"],
            ["--db", db_str, "degraded"],
            ["--db", db_str, "recall", "--query", "樟子松 烘干板材 需求20方", "--query-ts", "2026-11-15T10:00:00Z"],
            ["--db", db_str, "freeze-bay", "--bay-id", "MZL-D02", "--reason", "CLI测试冻结"],
            ["--db", db_str, "audit", "--limit", "5"],
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                exit_code = cli_main(argv)
            self.assertEqual(exit_code, 0)
            parsed = json.loads(buf.getvalue())
            self.assertIsInstance(parsed, dict)

    def test_extreme_logit_scale_end_to_end_stability(self) -> None:
        """TRAP-31: End-to-end recall under 10000x logit scale completes with finite probabilities."""
        out = self.engine.execute_recall(
            raw_query="北美白橡 烘干板材 需求30方",
            query_ts="2026-11-15T10:00:00Z",
            top_k=3,
            use_cache=False,
            logit_scale=10000.0,
        )
        self.assertTrue(out["debiased_summary"]["numerical_guard_triggered"])
        self.assertAlmostEqual(out["debiased_summary"]["probability_sum"], 1.0, places=9)


if __name__ == "__main__":
    unittest.main()
