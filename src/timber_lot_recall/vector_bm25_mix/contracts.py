"""Public contracts for dual-channel lexical BM25F and physical vector recall."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FusionConfig:
    """Configuration for scale-invariant heterogeneous channel fusion."""

    rrf_k: float = 45.0
    lexical_weight: float = 0.56
    vector_weight: float = 0.44
    quantile_blend: float = 0.30
    default_top_k: int = 12

    def to_dict(self) -> dict[str, Any]:
        return {
            "rrf_k": self.rrf_k,
            "lexical_weight": self.lexical_weight,
            "vector_weight": self.vector_weight,
            "quantile_blend": self.quantile_blend,
            "default_top_k": self.default_top_k,
        }


@dataclass(frozen=True)
class ChannelScores:
    """Per-lot raw scores, ranks, and rank-quantile signals across recall channels."""

    lexical_bm25f: float
    vector_cosine: float
    lexical_rank: int
    vector_rank: int
    lexical_quantile: float
    vector_quantile: float
    rrf_score: float
    fused_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "lexical_bm25f": round(self.lexical_bm25f, 6),
            "vector_cosine": round(self.vector_cosine, 6),
            "lexical_rank": self.lexical_rank,
            "vector_rank": self.vector_rank,
            "lexical_quantile": round(self.lexical_quantile, 6),
            "vector_quantile": round(self.vector_quantile, 6),
            "rrf_score": round(self.rrf_score, 6),
            "fused_score": round(self.fused_score, 6),
        }


@dataclass(frozen=True)
class HybridRecallHit:
    """Single recalled timber lot with fused score and source channel provenance."""

    lot_id: str
    bay_id: str
    species_latin: str
    species_common: str
    origin_region: str
    cut_form: str
    grade: str
    channels: ChannelScores
    matched_terms: tuple[str, ...] = ()
    recalled_by: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "bay_id": self.bay_id,
            "species_latin": self.species_latin,
            "species_common": self.species_common,
            "origin_region": self.origin_region,
            "cut_form": self.cut_form,
            "grade": self.grade,
            "channels": self.channels.to_dict(),
            "matched_terms": list(self.matched_terms),
            "recalled_by": list(self.recalled_by),
        }


@dataclass(frozen=True)
class HybridRecallBatch:
    """Complete dual-channel recall output for one parsed timber sourcing query."""

    query_id: str
    total_indexed_lots: int
    lexical_candidate_count: int
    vector_candidate_count: int
    hits: tuple[HybridRecallHit, ...] = ()
    fusion_method: str = "RRF_QUANTILE_BLEND"
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "total_indexed_lots": self.total_indexed_lots,
            "lexical_candidate_count": self.lexical_candidate_count,
            "vector_candidate_count": self.vector_candidate_count,
            "fusion_method": self.fusion_method,
            "notes": list(self.notes),
            "hits": [hit.to_dict() for hit in self.hits],
        }
