"""Public contracts for IPS exposure debiasing and numerically stable Softmax scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DebiasConfig:
    """Hyperparameters governing IPS position debiasing and calibrated Softmax scoring."""

    ips_decay_alpha: float = 0.72
    ips_min_propensity: float = 0.08
    ips_max_weight: float = 4.5
    temperature: float = 1.0
    w_fusion: float = 0.46
    w_pit_dispatch: float = 0.24
    w_pit_ctr_debiased: float = 0.18
    w_bay_readiness: float = 0.12

    def to_dict(self) -> dict[str, Any]:
        return {
            "ips_decay_alpha": self.ips_decay_alpha,
            "ips_min_propensity": self.ips_min_propensity,
            "ips_max_weight": self.ips_max_weight,
            "temperature": self.temperature,
            "w_fusion": self.w_fusion,
            "w_pit_dispatch": self.w_pit_dispatch,
            "w_pit_ctr_debiased": self.w_pit_ctr_debiased,
            "w_bay_readiness": self.w_bay_readiness,
        }


@dataclass(frozen=True)
class DebiasedLotCandidate:
    """Eligible timber lot enriched with IPS-debiased CTR, composite logit, and Softmax probability."""

    lot_id: str
    bay_id: str
    port_name: str
    species_latin: str
    species_common: str
    origin_region: str
    cut_form: str
    grade: str
    available_volume_m3: float
    unit_price_cny: float
    quarantine_action: str
    fusion_score: float
    pit_dispatch_rate: float
    raw_pit_ctr: float
    exposure_propensity: float
    ips_weight: float
    debiased_ctr: float
    bay_readiness_score: float
    composite_logit: float
    selection_probability: float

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
            "unit_price_cny": self.unit_price_cny,
            "quarantine_action": self.quarantine_action,
            "fusion_score": round(self.fusion_score, 6),
            "pit_dispatch_rate": round(self.pit_dispatch_rate, 6),
            "raw_pit_ctr": round(self.raw_pit_ctr, 6),
            "exposure_propensity": round(self.exposure_propensity, 6),
            "ips_weight": round(self.ips_weight, 6),
            "debiased_ctr": round(self.debiased_ctr, 6),
            "bay_readiness_score": round(self.bay_readiness_score, 6),
            "composite_logit": round(self.composite_logit, 6),
            "selection_probability": round(self.selection_probability, 6),
        }


@dataclass(frozen=True)
class DebiasedRankingBatch:
    """Calibrated, IPS-debiased ranked candidates ready for diversity reranking."""

    query_id: str
    candidates: tuple[DebiasedLotCandidate, ...] = ()
    log_partition: float = 0.0
    probability_sum: float = 0.0
    numerical_guard_triggered: bool = False
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "candidate_count": len(self.candidates),
            "log_partition": round(self.log_partition, 6),
            "probability_sum": round(self.probability_sum, 6),
            "numerical_guard_triggered": self.numerical_guard_triggered,
            "diagnostics": list(self.diagnostics),
            "candidates": [c.to_dict() for c in self.candidates],
        }
