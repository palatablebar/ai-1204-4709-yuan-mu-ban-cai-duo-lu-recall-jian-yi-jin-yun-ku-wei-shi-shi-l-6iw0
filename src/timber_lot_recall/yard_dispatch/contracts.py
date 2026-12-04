"""Public contracts for yard bay freeze status, capacity gating, and Point-in-Time features."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class YardBayState:
    """Operational snapshot of a physical timber port storage bay."""

    bay_id: str
    port_name: str
    region_code: str
    frozen: bool
    freeze_reason: str
    max_crane_load_m3: float
    available_trucks: int
    truck_capacity_m3: float
    fumigation_chamber_ready: bool
    updated_at: str
    revision: int = 1

    @property
    def dispatch_capacity_m3(self) -> float:
        return min(self.max_crane_load_m3, float(self.available_trucks) * self.truck_capacity_m3)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bay_id": self.bay_id,
            "port_name": self.port_name,
            "region_code": self.region_code,
            "frozen": self.frozen,
            "freeze_reason": self.freeze_reason,
            "max_crane_load_m3": self.max_crane_load_m3,
            "available_trucks": self.available_trucks,
            "truck_capacity_m3": self.truck_capacity_m3,
            "dispatch_capacity_m3": round(self.dispatch_capacity_m3, 2),
            "fumigation_chamber_ready": self.fumigation_chamber_ready,
            "updated_at": self.updated_at,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class PointInTimeLotFeatures:
    """Leakage-free historical telemetry features strictly bounded by event_ts <= query_ts."""

    lot_id: str
    cutoff_ts_epoch: int
    impressions: int
    clicks: int
    dispatch_ok: int
    dispatch_fail: int
    pit_ctr: float
    pit_dispatch_rate: float
    avg_exposure_position: float
    bay_readiness_score: float
    ignored_future_events: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "cutoff_ts_epoch": self.cutoff_ts_epoch,
            "impressions": self.impressions,
            "clicks": self.clicks,
            "dispatch_ok": self.dispatch_ok,
            "dispatch_fail": self.dispatch_fail,
            "pit_ctr": round(self.pit_ctr, 6),
            "pit_dispatch_rate": round(self.pit_dispatch_rate, 6),
            "avg_exposure_position": round(self.avg_exposure_position, 4),
            "bay_readiness_score": round(self.bay_readiness_score, 6),
            "ignored_future_events": self.ignored_future_events,
        }


@dataclass(frozen=True)
class DispatchCandidate:
    """Eligible timber lot cleared by quarantine and yard dispatch capacity checks."""

    lot_id: str
    bay_id: str
    port_name: str
    species_latin: str
    species_common: str
    origin_region: str
    cut_form: str
    grade: str
    available_volume_m3: float
    dispatch_capacity_m3: float
    unit_price_cny: float
    hall_exposure_slot: int
    quarantine_action: str
    pit_features: PointInTimeLotFeatures

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "port_name": self.port_name,
            "species_latin": self.species_latin,
            "species_common": self.species_common,
            "origin_region": self.origin_region,
            "cut_form": self.cut_form,
            "grade": self.grade,
            "available_volume_m3": self.available_volume_m3,
            "dispatch_capacity_m3": round(self.dispatch_capacity_m3, 2),
            "unit_price_cny": self.unit_price_cny,
            "hall_exposure_slot": self.hall_exposure_slot,
            "quarantine_action": self.quarantine_action,
            "pit_features": self.pit_features.to_dict(),
        }


@dataclass(frozen=True)
class DispatchFilterSummary:
    """Structured outcome of yard gating, rejection breakdown, and PiT feature assembly."""

    query_ts_epoch: int
    yard_revision: int
    eligible_candidates: tuple[DispatchCandidate, ...] = ()
    rejected_reasons: dict[str, str] = field(default_factory=dict)
    rejection_counts: dict[str, int] = field(default_factory=dict)
    consolidation_pool: tuple[DispatchCandidate, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_ts_epoch": self.query_ts_epoch,
            "yard_revision": self.yard_revision,
            "eligible_count": len(self.eligible_candidates),
            "eligible_candidates": [c.to_dict() for c in self.eligible_candidates],
            "rejected_reasons": dict(self.rejected_reasons),
            "rejection_counts": dict(self.rejection_counts),
            "consolidation_pool_count": len(self.consolidation_pool),
            "consolidation_pool": [c.to_dict() for c in self.consolidation_pool],
        }
