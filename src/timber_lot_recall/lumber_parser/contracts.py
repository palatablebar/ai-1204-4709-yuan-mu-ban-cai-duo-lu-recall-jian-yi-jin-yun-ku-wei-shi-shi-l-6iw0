"""Public data contracts for timber species parsing and specification normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class UnitNormalizationTrace:
    """Audit record of a single physical dimension unit conversion."""

    field_name: str
    raw_token: str
    normalized_value: float
    canonical_unit: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_name": self.field_name,
            "raw_token": self.raw_token,
            "normalized_value": round(self.normalized_value, 4),
            "canonical_unit": self.canonical_unit,
            "note": self.note,
        }


@dataclass(frozen=True)
class ParseDiagnostics:
    """Warnings and fallback decisions captured while parsing raw timber queries."""

    warnings: tuple[str, ...] = ()
    traces: tuple[UnitNormalizationTrace, ...] = ()
    degraded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "warnings": list(self.warnings),
            "traces": [trace.to_dict() for trace in self.traces],
            "degraded": self.degraded,
        }


@dataclass(frozen=True)
class TimberLotSpec:
    """Normalized physical and commercial specification of an inventory timber lot."""

    lot_id: str
    bay_id: str
    species_latin: str
    species_common: str
    origin_region: str
    cut_form: str
    grade: str
    grade_ordinal: float
    moisture_pct: float
    density_kg_m3: float
    diameter_cm: float
    length_m: float
    available_volume_m3: float
    unit_price_cny: float
    kiln_dried: bool
    bark_free: bool
    hall_exposure_slot: int
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "species_latin": self.species_latin,
            "species_common": self.species_common,
            "origin_region": self.origin_region,
            "cut_form": self.cut_form,
            "grade": self.grade,
            "grade_ordinal": self.grade_ordinal,
            "moisture_pct": self.moisture_pct,
            "density_kg_m3": self.density_kg_m3,
            "diameter_cm": self.diameter_cm,
            "length_m": self.length_m,
            "available_volume_m3": self.available_volume_m3,
            "unit_price_cny": self.unit_price_cny,
            "kiln_dried": self.kiln_dried,
            "bark_free": self.bark_free,
            "hall_exposure_slot": self.hall_exposure_slot,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ParsedSourcingQuery:
    """Canonicalized timber spot-sourcing query with locked UTC point-in-time timestamp."""

    query_id: str
    raw_query: str
    cleaned_query: str
    query_ts_epoch: int
    query_ts_iso: str
    species_latin_candidates: tuple[str, ...]
    lexical_tokens: tuple[str, ...]
    preferred_cut_form: str | None
    preferred_grade: str | None
    target_grade_ordinal: float | None
    max_moisture_pct: float | None
    target_moisture_pct: float | None
    target_diameter_cm: float | None
    target_length_m: float | None
    target_density_kg_m3: float | None
    required_volume_m3: float
    require_kiln_dried: bool
    top_k: int
    query_signature: str
    diagnostics: ParseDiagnostics = field(default_factory=ParseDiagnostics)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "query_ts_epoch": self.query_ts_epoch,
            "query_ts_iso": self.query_ts_iso,
            "species_latin_candidates": list(self.species_latin_candidates),
            "lexical_tokens": list(self.lexical_tokens),
            "preferred_cut_form": self.preferred_cut_form,
            "preferred_grade": self.preferred_grade,
            "target_grade_ordinal": self.target_grade_ordinal,
            "max_moisture_pct": self.max_moisture_pct,
            "target_moisture_pct": self.target_moisture_pct,
            "target_diameter_cm": self.target_diameter_cm,
            "target_length_m": self.target_length_m,
            "target_density_kg_m3": self.target_density_kg_m3,
            "required_volume_m3": self.required_volume_m3,
            "require_kiln_dried": self.require_kiln_dried,
            "top_k": self.top_k,
            "query_signature": self.query_signature,
            "diagnostics": self.diagnostics.to_dict(),
        }
