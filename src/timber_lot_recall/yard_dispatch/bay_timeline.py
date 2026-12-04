"""Yard bay freeze/capacity enforcement and strictly Point-in-Time telemetry feature assembler."""

from __future__ import annotations

from collections import Counter
from typing import Any

from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery, TimberLotSpec
from timber_lot_recall.quarantine_block.contracts import QuarantineVerdict
from timber_lot_recall.yard_dispatch.contracts import (
    DispatchCandidate,
    DispatchFilterSummary,
    PointInTimeLotFeatures,
    YardBayState,
)


def compute_bay_readiness(bay: YardBayState, required_volume_m3: float) -> float:
    """Score yard operational readiness from crane headroom, fleet slack, and fumigation support."""
    cap = bay.dispatch_capacity_m3
    if cap <= 0.0:
        return 0.0
    headroom_ratio = min(1.0, cap / max(required_volume_m3 * 2.5, 1.0))
    fleet_ratio = min(1.0, bay.available_trucks / 10.0)
    fumigation_bonus = 0.12 if bay.fumigation_chamber_ready else 0.0
    return min(1.0, 0.55 * headroom_ratio + 0.33 * fleet_ratio + fumigation_bonus)


def assemble_pit_features(
    lot: TimberLotSpec,
    bay: YardBayState,
    events: list[dict[str, Any]],
    query_ts_epoch: int,
    required_volume_m3: float,
) -> PointInTimeLotFeatures:
    """Assemble historical click & dispatch features strictly with event_ts_epoch <= query_ts_epoch."""
    impressions = 0
    clicks = 0
    dispatch_ok = 0
    dispatch_fail = 0
    positions: list[float] = []
    ignored_future = 0

    for ev in events:
        if ev.get("lot_id") != lot.lot_id:
            continue
        ev_epoch = int(ev["event_ts_epoch"])
        if ev_epoch > query_ts_epoch:
            ignored_future += 1
            continue
        ev_type = str(ev["event_type"]).upper()
        pos = float(ev.get("position", lot.hall_exposure_slot))
        if ev_type == "IMPRESSION":
            impressions += 1
            positions.append(max(1.0, pos))
        elif ev_type == "CLICK":
            clicks += 1
            positions.append(max(1.0, pos))
        elif ev_type == "DISPATCH_OK":
            dispatch_ok += 1
        elif ev_type == "DISPATCH_FAIL":
            dispatch_fail += 1

    # Empirical-Bayes smoothing prevents cold-start instability while keeping strict monotonicity
    pit_ctr = (clicks + 0.5) / (max(impressions, clicks) + 2.0)
    pit_dispatch_rate = (dispatch_ok + 1.5) / (dispatch_ok + dispatch_fail + 2.0)
    avg_pos = sum(positions) / len(positions) if positions else float(max(1, lot.hall_exposure_slot))
    readiness = compute_bay_readiness(bay, required_volume_m3)

    return PointInTimeLotFeatures(
        lot_id=lot.lot_id,
        cutoff_ts_epoch=int(query_ts_epoch),
        impressions=impressions,
        clicks=clicks,
        dispatch_ok=dispatch_ok,
        dispatch_fail=dispatch_fail,
        pit_ctr=pit_ctr,
        pit_dispatch_rate=pit_dispatch_rate,
        avg_exposure_position=avg_pos,
        bay_readiness_score=readiness,
        ignored_future_events=ignored_future,
    )


def evaluate_yard_dispatch_gate(
    query: ParsedSourcingQuery,
    lots: list[TimberLotSpec],
    bays_by_id: dict[str, YardBayState],
    verdicts_by_lot: dict[str, QuarantineVerdict],
    telemetry_events: list[dict[str, Any]],
    yard_revision: int,
    include_consolidation_pool: bool = False,
) -> DispatchFilterSummary:
    """Apply hard operational gates (quarantine, bay freeze, fumigation, capacity) and assemble PiT features.

    When ``include_consolidation_pool`` is enabled, lots that clear every safety gate but fail
    the single-lot volume or whole-order bay-capacity check are additionally surfaced in
    ``consolidation_pool`` so the cross-batch consolidator can combine them into one order.
    Their single-lot rejection reasons are preserved for funnel attrition attribution.
    """
    eligible: list[DispatchCandidate] = []
    pool: list[DispatchCandidate] = []
    rejected_reasons: dict[str, str] = {}
    counts: Counter[str] = Counter()

    events_by_lot: dict[str, list[dict[str, Any]]] = {}
    for ev in telemetry_events:
        events_by_lot.setdefault(str(ev["lot_id"]), []).append(ev)

    def build_candidate(lot: TimberLotSpec, bay: YardBayState, verdict: QuarantineVerdict | None) -> DispatchCandidate:
        pit_features = assemble_pit_features(
            lot=lot,
            bay=bay,
            events=events_by_lot.get(lot.lot_id, []),
            query_ts_epoch=query.query_ts_epoch,
            required_volume_m3=query.required_volume_m3,
        )
        return DispatchCandidate(
            lot_id=lot.lot_id,
            bay_id=bay.bay_id,
            port_name=bay.port_name,
            species_latin=lot.species_latin,
            species_common=lot.species_common,
            origin_region=lot.origin_region,
            cut_form=lot.cut_form,
            grade=lot.grade,
            available_volume_m3=lot.available_volume_m3,
            dispatch_capacity_m3=bay.dispatch_capacity_m3,
            unit_price_cny=lot.unit_price_cny,
            hall_exposure_slot=lot.hall_exposure_slot,
            quarantine_action=verdict.action if verdict is not None else "CLEAR",
            pit_features=pit_features,
        )

    for lot in lots:
        verdict = verdicts_by_lot.get(lot.lot_id)
        if verdict is not None and not verdict.allowed:
            rejected_reasons[lot.lot_id] = f"QUARANTINE_EMBARGO:{verdict.winning_rule_id}"
            counts["QUARANTINE_EMBARGO"] += 1
            continue

        bay = bays_by_id.get(lot.bay_id)
        if bay is None:
            rejected_reasons[lot.lot_id] = f"UNKNOWN_YARD_BAY:{lot.bay_id}"
            counts["UNKNOWN_YARD_BAY"] += 1
            continue

        if bay.frozen:
            rejected_reasons[lot.lot_id] = f"YARD_BAY_FROZEN:{bay.bay_id}:{bay.freeze_reason}"
            counts["YARD_BAY_FROZEN"] += 1
            continue

        if verdict is not None and verdict.requires_fumigation_chamber and not bay.fumigation_chamber_ready:
            rejected_reasons[lot.lot_id] = f"FUMIGATION_CHAMBER_UNAVAILABLE:{bay.bay_id}"
            counts["FUMIGATION_CHAMBER_UNAVAILABLE"] += 1
            continue

        if query.require_kiln_dried and not lot.kiln_dried:
            rejected_reasons[lot.lot_id] = "NOT_KILN_DRIED"
            counts["NOT_KILN_DRIED"] += 1
            continue

        volume_shortfall = lot.available_volume_m3 < query.required_volume_m3
        capacity_shortfall = bay.dispatch_capacity_m3 < query.required_volume_m3
        if volume_shortfall or capacity_shortfall:
            if volume_shortfall:
                rejected_reasons[lot.lot_id] = (
                    f"INSUFFICIENT_LOT_VOLUME:{lot.available_volume_m3:.1f}<{query.required_volume_m3:.1f}"
                )
                counts["INSUFFICIENT_LOT_VOLUME"] += 1
            else:
                rejected_reasons[lot.lot_id] = (
                    f"YARD_DISPATCH_CAPACITY_SHORTFALL:{bay.dispatch_capacity_m3:.1f}<{query.required_volume_m3:.1f}"
                )
                counts["YARD_DISPATCH_CAPACITY_SHORTFALL"] += 1
            if include_consolidation_pool:
                pool.append(build_candidate(lot, bay, verdict))
            continue

        eligible.append(build_candidate(lot, bay, verdict))

    return DispatchFilterSummary(
        query_ts_epoch=query.query_ts_epoch,
        yard_revision=yard_revision,
        eligible_candidates=tuple(eligible),
        rejected_reasons=rejected_reasons,
        rejection_counts=dict(sorted(counts.items())),
        consolidation_pool=tuple(pool),
    )
