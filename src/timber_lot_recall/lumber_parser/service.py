"""Service facade for M1 lumber_parser."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from timber_lot_recall.core.yard_vault import format_iso_utc, parse_iso_utc
from timber_lot_recall.lumber_parser.contracts import (
    ParseDiagnostics,
    ParsedSourcingQuery,
    TimberLotSpec,
)
from timber_lot_recall.lumber_parser.species_normalizer import (
    SPECIES_LEXICON,
    build_lexical_tokens,
    clean_query_text,
    detect_cut_form,
    detect_grade,
    extract_physical_specs,
    resolve_grade_ordinal,
    resolve_species_candidates,
)


class LumberParserService:
    """Parses raw timber spot-sourcing requests and normalizes lot specifications."""

    def parse_query(
        self,
        raw_query: str,
        query_ts: str | int,
        top_k: int = 8,
        query_id: str | None = None,
    ) -> ParsedSourcingQuery:
        cleaned = clean_query_text(raw_query)
        ts_epoch = parse_iso_utc(query_ts)
        ts_iso = format_iso_utc(ts_epoch)
        species_candidates = tuple(resolve_species_candidates(cleaned))
        cut_form = detect_cut_form(cleaned)
        grade = detect_grade(cleaned)
        grade_ordinal = resolve_grade_ordinal(grade) if grade else None
        specs, traces, warnings = extract_physical_specs(cleaned)

        target_density = specs["target_density_kg_m3"]
        if target_density is None and species_candidates:
            default_dens = SPECIES_LEXICON[species_candidates[0]].get("default_density")
            if isinstance(default_dens, (int, float)):
                target_density = float(default_dens)

        if not cleaned:
            warnings.append("Empty sourcing query received; returning degraded wildcard query")

        lexical_tokens = build_lexical_tokens(cleaned, species_candidates)
        safe_top_k = max(1, min(int(top_k), 50))

        sig_payload = {
            "cleaned": cleaned.lower(),
            "query_ts_epoch": ts_epoch,
            "species": list(species_candidates),
            "cut_form": cut_form,
            "grade": grade,
            "max_moisture_pct": specs["max_moisture_pct"],
            "target_moisture_pct": specs["target_moisture_pct"],
            "target_diameter_cm": specs["target_diameter_cm"],
            "target_length_m": specs["target_length_m"],
            "target_density_kg_m3": target_density,
            "required_volume_m3": specs["required_volume_m3"],
            "require_kiln_dried": specs["require_kiln_dried"],
            "top_k": safe_top_k,
        }
        signature = hashlib.sha256(
            json.dumps(sig_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:20]

        resolved_qid = query_id or f"Q-{signature[:10]}"
        diagnostics = ParseDiagnostics(
            warnings=tuple(warnings),
            traces=tuple(traces),
            degraded=bool(warnings) or not cleaned,
        )
        return ParsedSourcingQuery(
            query_id=resolved_qid,
            raw_query=raw_query,
            cleaned_query=cleaned,
            query_ts_epoch=ts_epoch,
            query_ts_iso=ts_iso,
            species_latin_candidates=species_candidates,
            lexical_tokens=lexical_tokens,
            preferred_cut_form=cut_form,
            preferred_grade=grade,
            target_grade_ordinal=grade_ordinal,
            max_moisture_pct=specs["max_moisture_pct"],  # type: ignore[arg-type]
            target_moisture_pct=specs["target_moisture_pct"],  # type: ignore[arg-type]
            target_diameter_cm=specs["target_diameter_cm"],  # type: ignore[arg-type]
            target_length_m=specs["target_length_m"],  # type: ignore[arg-type]
            target_density_kg_m3=target_density,  # type: ignore[arg-type]
            required_volume_m3=float(specs["required_volume_m3"]),  # type: ignore[arg-type]
            require_kiln_dried=bool(specs["require_kiln_dried"]),
            top_k=safe_top_k,
            query_signature=signature,
            diagnostics=diagnostics,
        )

    def normalize_lot_record(self, record: dict[str, Any]) -> TimberLotSpec:
        grade = str(record.get("grade", "B-1")).strip().upper()
        return TimberLotSpec(
            lot_id=str(record["lot_id"]),
            bay_id=str(record["bay_id"]),
            species_latin=str(record["species_latin"]).strip(),
            species_common=str(record["species_common"]).strip(),
            origin_region=str(record["origin_region"]).strip().upper(),
            cut_form=str(record["cut_form"]).strip().upper(),
            grade=grade,
            grade_ordinal=resolve_grade_ordinal(grade),
            moisture_pct=float(record["moisture_pct"]),
            density_kg_m3=float(record["density_kg_m3"]),
            diameter_cm=float(record["diameter_cm"]),
            length_m=float(record["length_m"]),
            available_volume_m3=float(record["available_volume_m3"]),
            unit_price_cny=float(record["unit_price_cny"]),
            kiln_dried=bool(record.get("kiln_dried")),
            bark_free=bool(record.get("bark_free")),
            hall_exposure_slot=max(1, int(record.get("hall_exposure_slot", 1))),
            notes=str(record.get("notes", "")),
        )

    def normalize_lots(self, records: list[dict[str, Any]]) -> list[TimberLotSpec]:
        return [self.normalize_lot_record(item) for item in records]
