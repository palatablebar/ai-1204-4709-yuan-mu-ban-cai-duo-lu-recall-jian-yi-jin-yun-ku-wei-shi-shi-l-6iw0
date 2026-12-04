"""Dual-channel BM25F inverted index, physical vector scorer, and scale-invariant RRF fusion."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any

from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery, TimberLotSpec
from timber_lot_recall.vector_bm25_mix.contracts import ChannelScores, FusionConfig

TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_]*|[\u4e00-\u9fff]{2,}")


def tokenize_field(text: str) -> list[str]:
    tokens: list[str] = []
    for tok in TOKEN_SPLIT_RE.findall(text):
        lowered = tok.lower()
        tokens.append(lowered)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", lowered):
            for size in (2, 3):
                for idx in range(0, len(lowered) - size + 1):
                    tokens.append(lowered[idx : idx + size])
    return tokens


class BM25FIndex:
    """Multi-field BM25F inverted index over timber lot taxonomic and trade attributes."""

    def __init__(
        self,
        lots: list[TimberLotSpec],
        k1: float = 1.35,
        field_weights: dict[str, float] | None = None,
        field_b: dict[str, float] | None = None,
    ) -> None:
        self.k1 = float(k1)
        self.field_weights = dict(
            field_weights
            or {
                "species_latin": 2.6,
                "species_common": 2.2,
                "origin_region": 1.7,
                "grade_tokens": 1.5,
                "cut_form": 1.3,
                "lot_notes": 0.9,
            }
        )
        self.field_b = dict(
            field_b
            or {
                "species_latin": 0.65,
                "species_common": 0.70,
                "origin_region": 0.55,
                "grade_tokens": 0.60,
                "cut_form": 0.50,
                "lot_notes": 0.75,
            }
        )
        self._lots: dict[str, TimberLotSpec] = {lot.lot_id: lot for lot in lots}
        self._doc_fields: dict[str, dict[str, Counter[str]]] = {}
        self._doc_field_lens: dict[str, dict[str, int]] = {}
        self._avgdl: dict[str, float] = {}
        self._df: Counter[str] = Counter()
        self._build_index(lots)

    def _extract_fields(self, lot: TimberLotSpec) -> dict[str, list[str]]:
        cut_alias = {
            "ROUND_LOG": "原木 round log",
            "SAWN_BOARD": "板材 锯材 规格材 sawn board",
            "TIMBER_BEAM": "方料 木方 梁柱 beam",
        }.get(lot.cut_form, lot.cut_form)
        dry_alias = "烘干 窑干 kd" if lot.kiln_dried else "湿材 原湿"
        return {
            "species_latin": tokenize_field(lot.species_latin),
            "species_common": tokenize_field(lot.species_common),
            "origin_region": tokenize_field(lot.origin_region.replace("-", " ")),
            "grade_tokens": tokenize_field(f"{lot.grade} {dry_alias}"),
            "cut_form": tokenize_field(f"{lot.cut_form} {cut_alias}"),
            "lot_notes": tokenize_field(lot.notes),
        }

    def _build_index(self, lots: list[TimberLotSpec]) -> None:
        field_totals: dict[str, int] = {name: 0 for name in self.field_weights}
        for lot in lots:
            extracted = self._extract_fields(lot)
            term_seen_in_doc: set[str] = set()
            self._doc_fields[lot.lot_id] = {}
            self._doc_field_lens[lot.lot_id] = {}
            for field_name in self.field_weights:
                toks = extracted.get(field_name, [])
                counts = Counter(toks)
                self._doc_fields[lot.lot_id][field_name] = counts
                self._doc_field_lens[lot.lot_id][field_name] = len(toks)
                field_totals[field_name] += len(toks)
                term_seen_in_doc.update(counts.keys())
            for term in term_seen_in_doc:
                self._df[term] += 1
        doc_count = max(1, len(lots))
        self._avgdl = {
            name: max(1.0, field_totals[name] / doc_count) for name in self.field_weights
        }

    def score_query(
        self, query: ParsedSourcingQuery, score_scale: float = 1.0
    ) -> tuple[dict[str, float], dict[str, tuple[str, ...]]]:
        if score_scale <= 0.0:
            raise ValueError("score_scale must be strictly positive")
        doc_count = len(self._lots)
        if doc_count == 0 or not query.lexical_tokens:
            return {}, {}

        scores: dict[str, float] = {}
        matched_map: dict[str, tuple[str, ...]] = {}
        for lot_id in self._lots:
            total = 0.0
            matched_terms: list[str] = []
            for term in query.lexical_tokens:
                df = self._df.get(term, 0)
                if df == 0:
                    continue
                pseudo_tf = 0.0
                for field_name, weight in self.field_weights.items():
                    tf = self._doc_fields[lot_id][field_name].get(term, 0)
                    if tf == 0:
                        continue
                    b_f = self.field_b.get(field_name, 0.6)
                    dl = self._doc_field_lens[lot_id][field_name]
                    avgdl = self._avgdl[field_name]
                    norm = (1.0 - b_f) + b_f * (dl / avgdl)
                    pseudo_tf += weight * (tf / max(norm, 1e-6))
                if pseudo_tf > 0.0:
                    idf = math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5))
                    total += idf * (pseudo_tf * (self.k1 + 1.0)) / (pseudo_tf + self.k1)
                    matched_terms.append(term)
            if total > 0.0:
                scores[lot_id] = total * score_scale
                matched_map[lot_id] = tuple(matched_terms)
        return scores, matched_map


class PhysicalVectorScorer:
    """Normalized physical-attribute dense vector representation and cosine similarity scorer."""

    def __init__(self, scales: dict[str, list[float]] | None = None) -> None:
        self.scales = scales or {
            "density_kg_m3": [320.0, 1180.0],
            "moisture_pct": [6.0, 55.0],
            "diameter_cm": [12.0, 95.0],
            "length_m": [2.0, 12.0],
            "grade_ordinal": [1.0, 5.0],
        }

    def _scale(self, field: str, value: float) -> float:
        lo, hi = self.scales[field]
        span = max(hi - lo, 1e-6)
        return min(max((value - lo) / span, 0.0), 1.0)

    def encode_lot(self, lot: TimberLotSpec, query: ParsedSourcingQuery) -> list[float]:
        species_match = 1.0 if lot.species_latin in query.species_latin_candidates else 0.15
        cut_match = 1.0 if (query.preferred_cut_form and lot.cut_form == query.preferred_cut_form) else 0.5
        kd_flag = 1.0 if lot.kiln_dried else 0.1
        return [
            self._scale("density_kg_m3", lot.density_kg_m3),
            self._scale("moisture_pct", lot.moisture_pct),
            self._scale("diameter_cm", lot.diameter_cm),
            self._scale("length_m", lot.length_m),
            self._scale("grade_ordinal", lot.grade_ordinal),
            kd_flag,
            species_match,
            cut_match,
        ]

    def encode_query(self, query: ParsedSourcingQuery) -> tuple[list[float], list[float]]:
        density = query.target_density_kg_m3 if query.target_density_kg_m3 is not None else 550.0
        moisture = query.target_moisture_pct if query.target_moisture_pct is not None else 16.0
        diameter = query.target_diameter_cm if query.target_diameter_cm is not None else 32.0
        length = query.target_length_m if query.target_length_m is not None else 5.0
        grade_ord = query.target_grade_ordinal if query.target_grade_ordinal is not None else 4.0
        kd_val = 1.0 if query.require_kiln_dried else 0.5

        q_vec = [
            self._scale("density_kg_m3", density),
            self._scale("moisture_pct", moisture),
            self._scale("diameter_cm", diameter),
            self._scale("length_m", length),
            self._scale("grade_ordinal", grade_ord),
            kd_val,
            1.0 if query.species_latin_candidates else 0.5,
            1.0 if query.preferred_cut_form else 0.5,
        ]
        dim_weights = [
            1.35 if query.target_density_kg_m3 is not None else 0.45,
            1.50 if query.target_moisture_pct is not None else 0.40,
            1.40 if query.target_diameter_cm is not None else 0.40,
            1.10 if query.target_length_m is not None else 0.35,
            1.20 if query.target_grade_ordinal is not None else 0.45,
            1.25 if query.require_kiln_dried else 0.25,
            1.80 if query.species_latin_candidates else 0.30,
            1.15 if query.preferred_cut_form else 0.25,
        ]
        return q_vec, dim_weights

    def score_lots(
        self,
        lots: list[TimberLotSpec],
        query: ParsedSourcingQuery,
        score_scale: float = 1.0,
    ) -> dict[str, float]:
        if score_scale <= 0.0:
            raise ValueError("score_scale must be strictly positive")
        if not lots:
            return {}
        q_vec, weights = self.encode_query(query)
        results: dict[str, float] = {}
        for lot in lots:
            l_vec = self.encode_lot(lot, query)
            dot = sum(w * a * b for w, a, b in zip(weights, q_vec, l_vec))
            norm_q = math.sqrt(sum(w * a * a for w, a in zip(weights, q_vec)))
            norm_l = math.sqrt(sum(w * b * b for w, b in zip(weights, l_vec)))
            cos_sim = dot / max(norm_q * norm_l, 1e-12)
            sq_dist = sum(w * ((a - b) ** 2) for w, a, b in zip(weights, q_vec, l_vec))
            proximity = math.exp(-1.25 * sq_dist)
            moisture_penalty = 1.0
            if query.max_moisture_pct is not None and lot.moisture_pct > query.max_moisture_pct:
                excess = lot.moisture_pct - query.max_moisture_pct
                moisture_penalty = math.exp(-0.18 * excess)
            combined = max(0.0, (0.55 * cos_sim + 0.45 * proximity) * moisture_penalty)
            results[lot.lot_id] = combined * score_scale
        return results


def _dense_ranks(score_map: dict[str, float], universe: list[str]) -> tuple[dict[str, int], dict[str, float]]:
    ordered = sorted(
        universe,
        key=lambda lid: (-score_map.get(lid, -math.inf), lid),
    )
    total = max(1, len(ordered))
    ranks: dict[str, int] = {}
    quantiles: dict[str, float] = {}
    for idx, lid in enumerate(ordered, start=1):
        ranks[lid] = idx
        quantiles[lid] = (total - idx + 1) / total
    return ranks, quantiles


def fuse_heterogeneous_channels(
    lexical_scores: dict[str, float],
    vector_scores: dict[str, float],
    config: FusionConfig,
) -> dict[str, ChannelScores]:
    """Scale-invariant RRF + empirical rank-quantile fusion across heterogeneous channels."""
    universe = sorted(set(lexical_scores.keys()) | set(vector_scores.keys()))
    if not universe:
        return {}

    lex_ranks, lex_quantiles = _dense_ranks(lexical_scores, universe)
    vec_ranks, vec_quantiles = _dense_ranks(vector_scores, universe)
    weight_sum = max(config.lexical_weight + config.vector_weight, 1e-9)
    w_lex = config.lexical_weight / weight_sum
    w_vec = config.vector_weight / weight_sum
    q_blend = min(max(config.quantile_blend, 0.0), 1.0)

    fused: dict[str, ChannelScores] = {}
    for lid in universe:
        l_rank = lex_ranks[lid]
        v_rank = vec_ranks[lid]
        l_q = lex_quantiles[lid]
        v_q = vec_quantiles[lid]
        rrf_val = w_lex / (config.rrf_k + l_rank) + w_vec / (config.rrf_k + v_rank)
        max_rrf = 1.0 / (config.rrf_k + 1.0)
        norm_rrf = rrf_val / max_rrf
        quantile_score = w_lex * l_q + w_vec * v_q
        fused_val = (1.0 - q_blend) * norm_rrf + q_blend * quantile_score
        fused[lid] = ChannelScores(
            lexical_bm25f=lexical_scores.get(lid, 0.0),
            vector_cosine=vector_scores.get(lid, 0.0),
            lexical_rank=l_rank,
            vector_rank=v_rank,
            lexical_quantile=l_q,
            vector_quantile=v_q,
            rrf_score=rrf_val,
            fused_score=fused_val,
        )
    return fused
