"""Sliding-window origin/species-grade diversity reranker and empty-hit status classifier."""

from __future__ import annotations

from collections import Counter
import math

from timber_lot_recall.exposure_debias.contracts import DebiasedLotCandidate
from timber_lot_recall.lot_diversifier.contracts import DiversifiedLotItem, DiversifyConfig


def compute_origin_entropy(items: list[DiversifiedLotItem]) -> tuple[int, float]:
    """Compute Shannon entropy over origin_region safely without 0/0 or log(0) errors."""
    if not items:
        return 0, 0.0
    counts = Counter(item.origin_region for item in items)
    total = len(items)
    entropy = 0.0
    for cnt in counts.values():
        p = cnt / total
        if p > 0.0:
            entropy -= p * math.log(p)
    return len(counts), entropy


def classify_recall_status(
    released_count: int,
    recalled_count: int,
    rejection_counts: dict[str, int],
    requested_top_k: int,
    parse_degraded: bool,
) -> tuple[str, list[str]]:
    """Return explicit operational status code for empty, degraded, or healthy recalls."""
    notes: list[str] = []
    if released_count == 0:
        if recalled_count == 0:
            notes.append("No timber lots matched query tokens or species taxonomy")
            return "EMPTY_NO_RECALL_HITS", notes
        embargo_cnt = rejection_counts.get("QUARANTINE_EMBARGO", 0)
        frozen_cnt = rejection_counts.get("YARD_BAY_FROZEN", 0)
        if embargo_cnt > 0 and embargo_cnt >= recalled_count:
            notes.append(f"All {recalled_count} recalled lots blocked by active quarantine embargo")
            return "EMPTY_ALL_QUARANTINED", notes
        if frozen_cnt > 0 and (frozen_cnt + embargo_cnt) >= recalled_count and embargo_cnt == 0:
            notes.append(f"All {recalled_count} recalled lots belong to frozen yard bays")
            return "EMPTY_ALL_BAYS_FROZEN", notes
        if embargo_cnt > 0 and frozen_cnt > 0 and (embargo_cnt + frozen_cnt) >= recalled_count:
            notes.append("All recalled lots blocked by combined quarantine embargoes and frozen yard bays")
            return "EMPTY_ALL_QUARANTINED", notes
        notes.append("All recalled lots filtered out by yard capacity, volume, or kiln-dry constraints")
        return "EMPTY_NO_DISPATCHABLE_LOTS", notes

    if parse_degraded:
        notes.append("Input query triggered parser normalization fallback warnings")
        return "DEGRADED_PARTIAL", notes
    if released_count < requested_top_k and sum(rejection_counts.values()) > 0:
        notes.append(
            f"Returned {released_count}/{requested_top_k} lots after operational/quarantine filtering"
        )
        return "OK_PARTIAL", notes
    return "OK", notes


def rerank_with_sliding_window(
    candidates: list[DebiasedLotCandidate],
    top_k: int,
    config: DiversifyConfig,
) -> list[DiversifiedLotItem]:
    """Greedy sliding-window diversity reranking over origin_region and (species_latin, grade)."""
    if not candidates or top_k <= 0:
        return []

    remaining = list(candidates)
    selected: list[DiversifiedLotItem] = []
    window_len = max(1, int(config.window_size))
    lookback = max(0, window_len - 1)

    while remaining and len(selected) < top_k:
        recent = selected[-lookback:] if lookback > 0 else []
        recent_origins = Counter(item.origin_region for item in recent)
        recent_sg = Counter((item.species_latin, item.grade) for item in recent)

        best_idx = 0
        best_tuple: tuple[int, float, float, str] | None = None
        best_penalty = 0.0
        best_adjusted = 0.0

        for idx, cand in enumerate(remaining):
            origin_excess = max(
                0, recent_origins[cand.origin_region] + 1 - config.max_per_origin_in_window
            )
            sg_key = (cand.species_latin, cand.grade)
            sg_excess = max(
                0, recent_sg[sg_key] + 1 - config.max_per_species_grade_in_window
            )
            violations = origin_excess + sg_excess
            penalty = float(violations) * config.diversity_penalty
            adjusted = cand.composite_logit - penalty
            # Prefer zero-violation candidates inside the sliding window, breaking ties by score
            feasible_flag = 1 if violations == 0 else 0
            key = (feasible_flag, adjusted, cand.selection_probability, cand.lot_id)
            if best_tuple is None or (
                key[0] > best_tuple[0]
                or (key[0] == best_tuple[0] and key[1] > best_tuple[1])
                or (key[0] == best_tuple[0] and key[1] == best_tuple[1] and key[2] > best_tuple[2])
                or (
                    key[0] == best_tuple[0]
                    and key[1] == best_tuple[1]
                    and key[2] == best_tuple[2]
                    and key[3] < best_tuple[3]
                )
            ):
                best_tuple = key
                best_idx = idx
                best_penalty = penalty
                best_adjusted = adjusted

        chosen = remaining.pop(best_idx)
        selected.append(
            DiversifiedLotItem(
                rank=len(selected) + 1,
                lot_id=chosen.lot_id,
                bay_id=chosen.bay_id,
                port_name=chosen.port_name,
                species_latin=chosen.species_latin,
                species_common=chosen.species_common,
                origin_region=chosen.origin_region,
                cut_form=chosen.cut_form,
                grade=chosen.grade,
                available_volume_m3=chosen.available_volume_m3,
                unit_price_cny=chosen.unit_price_cny,
                quarantine_action=chosen.quarantine_action,
                composite_logit=chosen.composite_logit,
                selection_probability=chosen.selection_probability,
                adjusted_score=best_adjusted,
                diversity_penalty_applied=best_penalty,
            )
        )
    return selected
