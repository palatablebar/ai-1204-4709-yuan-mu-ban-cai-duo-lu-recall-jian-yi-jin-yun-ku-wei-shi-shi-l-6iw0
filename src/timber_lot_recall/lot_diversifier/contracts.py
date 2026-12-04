"""Public contracts for sliding-window diversity reranking and revision-keyed recall cache."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DiversifyConfig:
    """Parameters governing sliding-window diversity constraints and cache TTL."""

    window_size: int = 3
    max_per_origin_in_window: int = 1
    max_per_species_grade_in_window: int = 1
    diversity_penalty: float = 0.18
    cache_ttl_seconds: int = 3600

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_size": self.window_size,
            "max_per_origin_in_window": self.max_per_origin_in_window,
            "max_per_species_grade_in_window": self.max_per_species_grade_in_window,
            "diversity_penalty": self.diversity_penalty,
            "cache_ttl_seconds": self.cache_ttl_seconds,
        }


@dataclass(frozen=True)
class DiversifiedLotItem:
    """Final ranked timber lot emitted in the sourcing release list."""

    rank: int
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
    composite_logit: float
    selection_probability: float
    adjusted_score: float
    diversity_penalty_applied: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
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
            "composite_logit": round(self.composite_logit, 6),
            "selection_probability": round(self.selection_probability, 6),
            "adjusted_score": round(self.adjusted_score, 6),
            "diversity_penalty_applied": round(self.diversity_penalty_applied, 6),
        }


@dataclass(frozen=True)
class DiversifiedRecallResult:
    """Final diversified timber lot list with explicit empty-hit status and cache metadata."""

    query_id: str
    query_signature: str
    status_code: str
    state_digest: str
    embargo_revision: int
    yard_revision: int
    cache_hit: bool
    items: tuple[DiversifiedLotItem, ...] = ()
    unique_origin_count: int = 0
    origin_entropy: float = 0.0
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "query_signature": self.query_signature,
            "status_code": self.status_code,
            "state_digest": self.state_digest,
            "embargo_revision": self.embargo_revision,
            "yard_revision": self.yard_revision,
            "cache_hit": self.cache_hit,
            "result_count": len(self.items),
            "unique_origin_count": self.unique_origin_count,
            "origin_entropy": round(self.origin_entropy, 6),
            "notes": list(self.notes),
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_cached_dict(cls, payload: dict[str, Any]) -> "DiversifiedRecallResult":
        items = tuple(
            DiversifiedLotItem(
                rank=int(row["rank"]),
                lot_id=str(row["lot_id"]),
                bay_id=str(row["bay_id"]),
                port_name=str(row["port_name"]),
                species_latin=str(row["species_latin"]),
                species_common=str(row["species_common"]),
                origin_region=str(row["origin_region"]),
                cut_form=str(row["cut_form"]),
                grade=str(row["grade"]),
                available_volume_m3=float(row["available_volume_m3"]),
                unit_price_cny=float(row["unit_price_cny"]),
                quarantine_action=str(row["quarantine_action"]),
                composite_logit=float(row["composite_logit"]),
                selection_probability=float(row["selection_probability"]),
                adjusted_score=float(row["adjusted_score"]),
                diversity_penalty_applied=float(row["diversity_penalty_applied"]),
            )
            for row in payload.get("items", [])
        )
        return cls(
            query_id=str(payload["query_id"]),
            query_signature=str(payload["query_signature"]),
            status_code=str(payload["status_code"]),
            state_digest=str(payload["state_digest"]),
            embargo_revision=int(payload["embargo_revision"]),
            yard_revision=int(payload["yard_revision"]),
            cache_hit=True,
            items=items,
            unique_origin_count=int(payload.get("unique_origin_count", 0)),
            origin_entropy=float(payload.get("origin_entropy", 0.0)),
            notes=tuple(payload.get("notes", ())),
        )
