"""Dedicated unit & integration tests for M8 cross_batch_consolidator.

Covers the five business guarantees:
1. Single-lot volume elimination no longer strands orders: compliant lots summing to the
   required volume form a ranked cross-batch release plan; residual gaps are kept explicit.
2. Same-bay concurrent co-supply shares one hoisting ledger by actual occupation and never
   double-allocates the margin to multiple batches.
3. Split-vs-capacity trade-offs (hoisting jobs, short-haul legs, loading window) are
   arbitrated by a deterministic cost model.
4. Embargo/bay-freeze events hitting occupied lots revoke the original holds; re-runs never
   create replacement holds on blocked lots; vouchers remain reviewable.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from timber_lot_recall.cli import TimberRecallEngine
from timber_lot_recall.cross_batch_consolidator.consolidation_allocator import (
    optimize_consolidation,
    rank_candidates,
)
from timber_lot_recall.cross_batch_consolidator.contracts import (
    ConsolidationPolicy,
    PlanCandidate,
)
from timber_lot_recall.core.yard_vault import default_sample_dir

TS = "2026-11-15T10:00:00Z"


def _cand(lot_id: str, bay: str, volume: float, logit: float) -> PlanCandidate:
    return PlanCandidate(
        lot_id=lot_id,
        bay_id=bay,
        available_volume_m3=volume,
        composite_logit=logit,
        individually_sufficient=False,
    )


class TestConsolidationAllocator(unittest.TestCase):
    """Pure optimizer behavior: deterministic, capacity-safe, cost-arbitrated."""

    def test_cross_batch_exact_fill_with_single_split(self) -> None:
        cands = [_cand("A", "BAY1", 60.0, 0.9), _cand("B", "BAY1", 60.0, 0.8)]
        metrics = optimize_consolidation(
            candidates=cands,
            required_volume_m3=100.0,
            bay_capacity_m3={"BAY1": 500.0},
            bay_preoccupied_m3={},
            policy=ConsolidationPolicy(),
        )
        self.assertAlmostEqual(metrics["filled"], 100.0)
        self.assertAlmostEqual(metrics["gap"], 0.0)
        self.assertEqual(metrics["splits"], 1)
        self.assertEqual(metrics["line_count"], 2)
        takes = dict((c.lot_id, t) for c, t in metrics["takes"])
        self.assertAlmostEqual(takes["A"], 60.0)  # higher-ranked lot taken whole first
        self.assertAlmostEqual(takes["B"], 40.0)

    def test_split_arbitration_prefers_whole_lots_when_split_costly(self) -> None:
        """拆批能补足缺口但成本高时，系统裁决少拆并保留缺口。"""
        cands = [_cand("A", "BAY1", 60.0, 0.9), _cand("B", "BAY1", 60.0, 0.8)]
        cheap = ConsolidationPolicy()
        exact = optimize_consolidation(cands, 100.0, {"BAY1": 500.0}, {}, cheap)
        self.assertAlmostEqual(exact["gap"], 0.0)
        self.assertEqual(exact["splits"], 1)

        costly = replace(cheap, split_cost_cny=100000.0)
        whole = optimize_consolidation(cands, 100.0, {"BAY1": 500.0}, {}, costly)
        self.assertAlmostEqual(whole["filled"], 60.0)
        self.assertAlmostEqual(whole["gap"], 40.0)
        self.assertEqual(whole["splits"], 0)

    def test_loading_window_violation_tips_arbitration_to_fewer_lines(self) -> None:
        """多拆多行会错过装车窗口时，系统裁决少行方案并接受缺口。"""
        cands = [_cand("A", "BAY1", 60.0, 0.9), _cand("B", "BAY1", 60.0, 0.8)]
        tight = ConsolidationPolicy(
            loading_window_minutes=60.0,
            base_handling_minutes=30.0,
            per_line_minutes=25.0,
            per_split_minutes=20.0,
            window_violation_penalty_cny=40000.0,
            shortfall_penalty_per_m3_cny=50.0,
        )
        metrics = optimize_consolidation(cands, 100.0, {"BAY1": 500.0}, {}, tight)
        self.assertTrue(metrics["window_feasible"])
        self.assertEqual(metrics["line_count"], 1)
        self.assertAlmostEqual(metrics["gap"], 40.0)

    def test_bay_preoccupation_caps_lines_by_actual_occupation(self) -> None:
        """吊装余量按实际占用扣减，已被占用的库容不会重复分给新批次。"""
        cands = [_cand("A", "BAY1", 80.0, 0.9), _cand("B", "BAY2", 50.0, 0.8)]
        metrics = optimize_consolidation(
            candidates=cands,
            required_volume_m3=90.0,
            bay_capacity_m3={"BAY1": 100.0, "BAY2": 100.0},
            bay_preoccupied_m3={"BAY1": 70.0},
            policy=ConsolidationPolicy(),
        )
        takes = dict((c.lot_id, t) for c, t in metrics["takes"])
        self.assertAlmostEqual(takes["A"], 30.0)  # 100 - 70 preoccupied
        self.assertAlmostEqual(takes["B"], 50.0)
        self.assertAlmostEqual(metrics["filled"], 80.0)
        self.assertAlmostEqual(metrics["gap"], 10.0)

    def test_min_split_volume_and_max_splits_hard_constraints(self) -> None:
        cands = [_cand("A", "BAY1", 100.0, 0.9), _cand("B", "BAY1", 100.0, 0.8)]
        policy = ConsolidationPolicy(min_split_volume_m3=2.0)
        tiny = optimize_consolidation(cands, 101.0, {"BAY1": 500.0}, {}, policy)
        self.assertAlmostEqual(tiny["filled"], 100.0)  # 1m3 split take below minimum rejected
        self.assertAlmostEqual(tiny["gap"], 1.0)
        self.assertEqual(tiny["splits"], 0)

        no_split = replace(policy, max_splits=0)
        capped = optimize_consolidation(cands, 150.0, {"BAY1": 500.0}, {}, no_split)
        self.assertAlmostEqual(capped["filled"], 100.0)
        self.assertAlmostEqual(capped["gap"], 50.0)
        self.assertEqual(capped["splits"], 0)

    def test_deterministic_under_candidate_shuffle(self) -> None:
        base = [
            _cand("A", "BAY1", 60.0, 0.9),
            _cand("B", "BAY2", 45.0, 0.8),
            _cand("C", "BAY1", 30.0, 0.7),
        ]
        policy = ConsolidationPolicy()
        caps = {"BAY1": 500.0, "BAY2": 500.0}
        first = optimize_consolidation(base, 90.0, caps, {}, policy)
        shuffled = optimize_consolidation(list(reversed(base)), 90.0, caps, {}, policy)
        self.assertEqual(first["signature"], shuffled["signature"])
        self.assertAlmostEqual(first["cost"], shuffled["cost"])

    def test_rank_candidates_orders_by_logit_volume_lot(self) -> None:
        ranked = rank_candidates(
            [_cand("B", "BAY1", 50.0, 0.5), _cand("A", "BAY1", 80.0, 0.5), _cand("C", "BAY1", 10.0, 0.9)]
        )
        self.assertEqual([c.lot_id for c in ranked], ["C", "A", "B"])


class TestCrossBatchConsolidator(unittest.TestCase):
    """Engine-level integration over the SQLite WAL vault."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "consolidator_vault.sqlite3"
        self.engine = TimberRecallEngine(db_path=self.db_path, auto_seed=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _emergency_rule(self) -> dict:
        pack = json.loads(
            (default_sample_dir() / "quarantine_embargo_pack.json").read_text(encoding="utf-8")
        )
        return pack["emergency_update_embargo"]

    def test_single_batch_covered_when_one_lot_suffices(self) -> None:
        out = self.engine.execute_recall("辐射松 需求50方", TS, top_k=5, use_cache=False)
        plan = out["allocation"]
        self.assertEqual(plan["plan_status"], "SINGLE_BATCH_COVERED")
        self.assertEqual(len(plan["lines"]), 1)
        self.assertAlmostEqual(plan["allocated_total_m3"], 50.0)
        self.assertAlmostEqual(plan["gap_volume_m3"], 0.0)
        self.assertEqual(plan["lines"][0]["lot_id"], "LOT-NZ-RAD-002")

    def test_cross_batch_fulfilled_with_ranked_release_lines(self) -> None:
        """单批不足时，合规批次加总够量形成跨批召回与放行排位结果。"""
        out = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        plan = out["allocation"]
        self.assertEqual(plan["plan_status"], "CROSS_BATCH_FULFILLED")
        self.assertAlmostEqual(plan["allocated_total_m3"], 150.0)
        self.assertAlmostEqual(plan["gap_volume_m3"], 0.0)
        self.assertEqual([line["rank"] for line in plan["lines"]], [1, 2])
        self.assertEqual(plan["lines"][0]["lot_id"], "LOT-FI-SPR-010")
        self.assertFalse(plan["lines"][0]["is_split"])
        self.assertTrue(plan["lines"][1]["is_split"])
        self.assertEqual(plan["splits_used"], 1)
        self.assertEqual(plan["short_haul_legs"], 0)
        self.assertGreaterEqual(len(plan["rationale"]), 2)
        # Voucher carries the reviewable plan
        self.assertEqual(out["audit_voucher"]["allocation"]["plan_id"], plan["plan_id"])

    def test_gap_retained_when_compliant_sum_still_insufficient(self) -> None:
        """合规批次加总仍不足（且受同库吊装余量约束）时保留缺口。"""
        out = self.engine.execute_recall("辐射松 需求400方", TS, top_k=5, use_cache=False)
        plan = out["allocation"]
        self.assertEqual(plan["plan_status"], "CROSS_BATCH_PARTIAL_GAP")
        # LS-C07 hoisting ledger caps the cross-batch fill at 220 of the 290 m3 lot volume
        self.assertAlmostEqual(plan["allocated_total_m3"], 220.0)
        self.assertAlmostEqual(plan["gap_volume_m3"], 180.0)
        ledger = {b["bay_id"]: b for b in plan["bay_ledgers"]}["LS-C07"]
        self.assertAlmostEqual(ledger["this_plan_hold_m3"], 220.0)
        self.assertAlmostEqual(ledger["remaining_after_m3"], 0.0)

    def test_no_compliant_supply_when_all_blocked_or_frozen(self) -> None:
        out = self.engine.execute_recall("美国白蜡木 需求20方", TS, top_k=5, use_cache=False)
        plan = out["allocation"]
        self.assertEqual(plan["plan_status"], "NO_COMPLIANT_SUPPLY")
        self.assertAlmostEqual(plan["gap_volume_m3"], 20.0)
        self.assertEqual(out["dispatch_summary"]["consolidation_pool_count"], 0)
        self.assertEqual(plan["lines"], [])

    def test_same_bay_concurrent_cosupply_never_double_allocates(self) -> None:
        """同库并发合供：吊装余量按实际占用扣减，不能重复分给多个批次。"""
        first = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        self.assertEqual(first["allocation"]["plan_status"], "CROSS_BATCH_FULFILLED")

        second = self.engine.execute_recall("云杉板材 需求80方", TS, top_k=5, use_cache=False)
        plan = second["allocation"]
        # TC-A04 margin is actually occupied (150/160); only 10 m3 remains for the new order
        self.assertEqual(plan["plan_status"], "CROSS_BATCH_PARTIAL_GAP")
        tc_lines = [l for l in plan["lines"] if l["bay_id"] == "TC-A04"]
        self.assertAlmostEqual(sum(l["allocated_volume_m3"] for l in tc_lines), 10.0)

        occupancy = self.engine.consolidator.bay_occupancy(
            second["parsed_query"]["query_ts_epoch"]
        )["TC-A04"]
        self.assertAlmostEqual(occupancy["held_m3"], 160.0)
        self.assertAlmostEqual(occupancy["remaining_m3"], 0.0)
        self.assertLessEqual(occupancy["held_m3"], occupancy["dispatch_capacity_m3"])

    def test_rerun_same_query_reuses_holds_without_new_occupation(self) -> None:
        """重跑（同 query_signature + state_digest）复用既有占位，不得新增占位。"""
        first = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        second = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        self.assertFalse(first["allocation"]["holds_reused"])
        self.assertTrue(second["allocation"]["holds_reused"])
        self.assertEqual(first["allocation"]["plan_id"], second["allocation"]["plan_id"])
        self.assertEqual(first["allocation"]["hold_ids"], second["allocation"]["hold_ids"])
        holds = self.engine.vault.list_holds(status="HELD")
        self.assertEqual(len(holds), 2)  # exactly the two lines of the first plan

    def test_embargo_revokes_occupied_hold_and_rerun_adds_none(self) -> None:
        """禁运命中已占批次：原占位撤销、重跑不新增占位、凭证可复核。"""
        before = self.engine.execute_recall("辐射松 需求120方", TS, top_k=5, use_cache=False)
        self.assertEqual(before["allocation"]["plan_status"], "SINGLE_BATCH_COVERED")
        held_lot = before["allocation"]["lines"][0]["lot_id"]
        self.assertEqual(held_lot, "LOT-NZ-RAD-002")
        hold_id = before["allocation"]["hold_ids"][0]

        event = self.engine.issue_embargo(
            self._emergency_rule(),
            now_epoch=before["parsed_query"]["query_ts_epoch"] + 300,
        )
        revoked = event["revoked_holds"]
        self.assertEqual(len(revoked), 1)
        self.assertEqual(revoked[0]["hold_id"], hold_id)
        self.assertEqual(revoked[0]["lot_id"], "LOT-NZ-RAD-002")
        self.assertIn("QRN-2026-901", revoked[0]["revoke_reason"])

        after = self.engine.execute_recall("辐射松 需求120方", TS, top_k=5, use_cache=False)
        plan = after["allocation"]
        self.assertEqual(plan["plan_status"], "CROSS_BATCH_PARTIAL_GAP")
        self.assertNotIn("LOT-NZ-RAD-002", [l["lot_id"] for l in plan["lines"]])
        self.assertAlmostEqual(plan["allocated_total_m3"], 110.0)
        self.assertAlmostEqual(plan["gap_volume_m3"], 10.0)

        holds_on_002 = [
            h for h in self.engine.vault.list_holds() if h["lot_id"] == "LOT-NZ-RAD-002"
        ]
        self.assertEqual(len(holds_on_002), 1)  # no new hold created on the embargoed lot
        self.assertEqual(holds_on_002[0]["status"], "REVOKED")

        # Voucher of the re-run is persisted and reviewable with the new plan
        voucher = after["audit_voucher"]
        self.assertEqual(voucher["allocation"]["plan_status"], "CROSS_BATCH_PARTIAL_GAP")
        fetched = self.engine.audit.get_voucher(voucher["voucher_id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["allocation"]["plan_id"], plan["plan_id"])

    def test_bay_freeze_revokes_hold_and_unfreeze_never_restores(self) -> None:
        """冻库命中已占批次：原占位撤销且解冻后不恢复。"""
        out = self.engine.execute_recall("北美白橡 FAS 烘干板材 需求30方", TS, top_k=4, use_cache=False)
        self.assertEqual(out["allocation"]["lines"][0]["bay_id"], "ZJG-B12")
        hold_id = out["allocation"]["hold_ids"][0]
        ts_epoch = out["parsed_query"]["query_ts_epoch"]

        freeze = self.engine.freeze_bay("ZJG-B12", "保税库盘点", frozen=True, now_epoch=ts_epoch + 60)
        self.assertEqual(len(freeze["revoked_holds"]), 1)
        self.assertEqual(freeze["revoked_holds"][0]["hold_id"], hold_id)
        self.assertIn("YARD_BAY_FROZEN", freeze["revoked_holds"][0]["revoke_reason"])

        self.engine.freeze_bay("ZJG-B12", "盘点结束", frozen=False, now_epoch=ts_epoch + 120)
        stored = {h["hold_id"]: h for h in self.engine.vault.list_holds()}
        self.assertEqual(stored[hold_id]["status"], "REVOKED")  # 原占位不得保留/恢复

    def test_hold_expiry_releases_bay_capacity(self) -> None:
        """占位随装车窗口过期自动释放吊装余量。"""
        out = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        ts_epoch = out["parsed_query"]["query_ts_epoch"]
        occupancy_now = self.engine.consolidator.bay_occupancy(ts_epoch)["TC-A04"]
        self.assertAlmostEqual(occupancy_now["held_m3"], 150.0)

        later = ts_epoch + 5 * 3600  # beyond the 240-minute hold TTL
        occupancy_later = self.engine.consolidator.bay_occupancy(later)["TC-A04"]
        self.assertAlmostEqual(occupancy_later["held_m3"], 0.0)
        self.assertAlmostEqual(occupancy_later["remaining_m3"], occupancy_later["dispatch_capacity_m3"])
        expired = self.engine.vault.list_holds(status="EXPIRED")
        self.assertEqual(len(expired), 2)

    def test_future_created_holds_do_not_occupy_at_earlier_pit(self) -> None:
        """更晚 PIT 创建的占位不计入更早 PIT 查询的吊装余量（半开区间 [created, expires)）。"""
        late = self.engine.execute_recall("欧洲云杉 需求150方", "2026-11-20T00:00:00Z", top_k=5, use_cache=False)
        self.assertEqual(late["allocation"]["plan_status"], "CROSS_BATCH_FULFILLED")

        early = self.engine.execute_recall("云杉板材 需求80方", TS, top_k=5, use_cache=False)
        plan = early["allocation"]
        self.assertEqual(plan["plan_status"], "SINGLE_BATCH_COVERED")
        ledger = {b["bay_id"]: b for b in plan["bay_ledgers"]}["TC-A04"]
        self.assertAlmostEqual(ledger["pre_existing_hold_m3"], 0.0)

        occupancy = self.engine.consolidator.bay_occupancy(
            early["parsed_query"]["query_ts_epoch"]
        )["TC-A04"]
        self.assertAlmostEqual(occupancy["held_m3"], 80.0)  # only the early query's own hold

    def test_voucher_allocation_checksum_deterministic_across_rerun(self) -> None:
        first = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        second = self.engine.execute_recall("欧洲云杉 需求150方", TS, top_k=5, use_cache=False)
        self.assertEqual(
            first["audit_voucher"]["voucher_checksum"],
            second["audit_voucher"]["voucher_checksum"],
        )
        allocation = first["audit_voucher"]["allocation"]
        self.assertEqual(allocation["plan_status"], "CROSS_BATCH_FULFILLED")
        self.assertEqual(len(allocation["hold_ids"]), 2)
        self.assertIn("bay_ledgers", allocation)


if __name__ == "__main__":
    unittest.main()
