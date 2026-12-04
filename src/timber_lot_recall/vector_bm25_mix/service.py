"""Service facade for M2 vector_bm25_mix."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery, TimberLotSpec
from timber_lot_recall.vector_bm25_mix.contracts import (
    FusionConfig,
    HybridRecallBatch,
    HybridRecallHit,
)
from timber_lot_recall.vector_bm25_mix.hybrid_matcher import (
    BM25FIndex,
    PhysicalVectorScorer,
    fuse_heterogeneous_channels,
)


class VectorBM25MixService:
    """Executes BM25F lexical and physical-vector dual recall with scale-invariant RRF fusion."""

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        cfg = policy or {}
        bm25_cfg = cfg.get("bm25f", {})
        fusion_cfg = cfg.get("hybrid_fusion", {})
        self.k1 = float(bm25_cfg.get("k1", 1.35))
        self.field_weights = bm25_cfg.get("field_weights")
        self.field_b = bm25_cfg.get("field_b")
        self.scales = cfg.get("physical_vector_scales")
        self.fusion_config = FusionConfig(
            rrf_k=float(fusion_cfg.get("rrf_k", 45.0)),
            lexical_weight=float(fusion_cfg.get("lexical_weight", 0.56)),
            vector_weight=float(fusion_cfg.get("vector_weight", 0.44)),
            quantile_blend=float(fusion_cfg.get("quantile_blend", 0.30)),
            default_top_k=int(fusion_cfg.get("default_top_k", 12)),
        )

    def recall(
        self,
        query: ParsedSourcingQuery,
        lots: list[TimberLotSpec],
        top_n: int | None = None,
        lexical_scale: float = 1.0,
        vector_scale: float = 1.0,
    ) -> HybridRecallBatch:
        if not lots:
            return HybridRecallBatch(
                query_id=query.query_id,
                total_indexed_lots=0,
                lexical_candidate_count=0,
                vector_candidate_count=0,
                hits=(),
                notes=("Empty timber lot inventory",),
            )

        bm25 = BM25FIndex(
            lots=lots,
            k1=self.k1,
            field_weights=self.field_weights,
            field_b=self.field_b,
        )
        vec_scorer = PhysicalVectorScorer(scales=self.scales)

        lexical_scores, matched_terms_map = bm25.score_query(query, score_scale=lexical_scale)
        vector_scores = vec_scorer.score_lots(lots, query, score_scale=vector_scale)

        # Restrict candidate pool to lots matching requested taxonomic species when specified
        if query.species_latin_candidates:
            candidate_ids = {
                lot.lot_id
                for lot in lots
                if lot.species_latin in query.species_latin_candidates
            }
        elif lexical_scores:
            candidate_ids = set(lexical_scores.keys())
        else:
            candidate_ids = set()

        filtered_lex = {lid: lexical_scores[lid] for lid in candidate_ids if lid in lexical_scores}
        filtered_vec = {lid: vector_scores[lid] for lid in candidate_ids if lid in vector_scores}

        if not candidate_ids:
            return HybridRecallBatch(
                query_id=query.query_id,
                total_indexed_lots=len(lots),
                lexical_candidate_count=0,
                vector_candidate_count=0,
                hits=(),
                notes=("No timber lots matched lexical or taxonomic species constraints",),
            )

        fused_map = fuse_heterogeneous_channels(filtered_lex, filtered_vec, self.fusion_config)
        lot_lookup = {lot.lot_id: lot for lot in lots}
        limit = max(1, int(top_n if top_n is not None else max(query.top_k * 2, self.fusion_config.default_top_k)))

        ranked_ids = sorted(
            fused_map.keys(),
            key=lambda lid: (-fused_map[lid].fused_score, fused_map[lid].lexical_rank, lid),
        )[:limit]

        hits: list[HybridRecallHit] = []
        for lid in ranked_ids:
            lot = lot_lookup[lid]
            sources: list[str] = []
            if lid in filtered_lex and filtered_lex[lid] > 0.0:
                sources.append("BM25F")
            if lid in filtered_vec and filtered_vec[lid] > 0.0:
                sources.append("PHYSICAL_VECTOR")
            hits.append(
                HybridRecallHit(
                    lot_id=lot.lot_id,
                    bay_id=lot.bay_id,
                    species_latin=lot.species_latin,
                    species_common=lot.species_common,
                    origin_region=lot.origin_region,
                    cut_form=lot.cut_form,
                    grade=lot.grade,
                    channels=fused_map[lid],
                    matched_terms=matched_terms_map.get(lid, ()),
                    recalled_by=tuple(sources),
                )
            )

        return HybridRecallBatch(
            query_id=query.query_id,
            total_indexed_lots=len(lots),
            lexical_candidate_count=len(filtered_lex),
            vector_candidate_count=len(filtered_vec),
            hits=tuple(hits),
        )
