"""IPS exposure propensity debiasing and overflow/underflow-safe LogSumExp & Softmax engine."""

from __future__ import annotations

import math

from timber_lot_recall.exposure_debias.contracts import (
    DebiasConfig,
    DebiasedLotCandidate,
    DebiasedRankingBatch,
)
from timber_lot_recall.vector_bm25_mix.contracts import HybridRecallHit
from timber_lot_recall.yard_dispatch.contracts import DispatchCandidate


def examination_propensity(position: float, config: DebiasConfig) -> float:
    """Position-based examination probability P(E=1 | pos) = max(p_min, 1 / pos^alpha)."""
    pos = max(1.0, float(position))
    raw_propensity = 1.0 / (pos ** config.ips_decay_alpha)
    return max(config.ips_min_propensity, min(1.0, raw_propensity))


def clipped_ips_weight(propensity: float, config: DebiasConfig) -> float:
    """Variance-controlled clipped inverse propensity score weight."""
    safe_p = max(propensity, config.ips_min_propensity, 1e-6)
    return min(config.ips_max_weight, 1.0 / safe_p)


def _sanitize_logits(logits: list[float]) -> tuple[list[float], bool]:
    sanitized: list[float] = []
    guarded = False
    for raw in logits:
        val = float(raw)
        if math.isnan(val):
            sanitized.append(-1e6)
            guarded = True
        elif math.isinf(val):
            sanitized.append(1e6 if val > 0 else -1e6)
            guarded = True
        else:
            if abs(val) > 500.0:
                guarded = True
            sanitized.append(val)
    return sanitized, guarded


def stable_logsumexp(logits: list[float]) -> float:
    """Numerically stable log(sum(exp(x_i))) via max-shift without overflow or NaN."""
    if not logits:
        return 0.0
    clean, _ = _sanitize_logits(logits)
    max_val = max(clean)
    acc = 0.0
    for val in clean:
        diff = val - max_val
        if diff > -700.0:
            acc += math.exp(diff)
    return max_val + math.log(max(acc, 1e-300))


def stable_softmax(logits: list[float], temperature: float = 1.0) -> tuple[list[float], float, bool]:
    """Overflow/underflow-safe Softmax returning finite probabilities summing to 1.0."""
    if not logits:
        return [], 0.0, False
    temp = max(float(temperature), 1e-6)
    clean, guarded = _sanitize_logits(logits)
    scaled = [val / temp for val in clean]
    max_val = max(scaled)

    exps: list[float] = []
    for val in scaled:
        diff = val - max_val
        if diff < -700.0:
            exps.append(0.0)
        else:
            exps.append(math.exp(diff))
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(scaled)
        return [uniform] * len(scaled), max_val, True

    probs = [val / denom for val in exps]
    lse = max_val + math.log(denom)
    return probs, lse, guarded


def rank_with_ips_and_softmax(
    query_id: str,
    recall_hits_by_lot: dict[str, HybridRecallHit],
    dispatch_candidates: list[DispatchCandidate],
    config: DebiasConfig,
    logit_scale: float = 1.0,
) -> DebiasedRankingBatch:
    """Combine hybrid fusion score, PiT reliability, and IPS-debiased CTR into stable probabilities."""
    if not dispatch_candidates:
        return DebiasedRankingBatch(
            query_id=query_id,
            candidates=(),
            log_partition=0.0,
            probability_sum=0.0,
            numerical_guard_triggered=False,
            diagnostics=("No eligible dispatch candidates to score",),
        )

    intermediate: list[dict[str, object]] = []
    logits: list[float] = []

    for cand in dispatch_candidates:
        hit = recall_hits_by_lot.get(cand.lot_id)
        fusion_score = hit.channels.fused_score if hit is not None else 0.0
        pit = cand.pit_features
        propensity = examination_propensity(pit.avg_exposure_position, config)
        ips_w = clipped_ips_weight(propensity, config)
        # Scale-normalized IPS adjustment keeps debiased CTR bounded in [0, 1]
        norm_ips_factor = ips_w / max(config.ips_max_weight, 1e-6)
        debiased_ctr = min(1.0, pit.pit_ctr * (0.45 + 0.85 * norm_ips_factor))

        logit = (
            config.w_fusion * fusion_score
            + config.w_pit_dispatch * pit.pit_dispatch_rate
            + config.w_pit_ctr_debiased * debiased_ctr
            + config.w_bay_readiness * pit.bay_readiness_score
        ) * float(logit_scale)

        logits.append(logit)
        intermediate.append(
            {
                "cand": cand,
                "fusion_score": fusion_score,
                "propensity": propensity,
                "ips_w": ips_w,
                "debiased_ctr": debiased_ctr,
                "logit": logit,
            }
        )

    probs, lse, guarded = stable_softmax(logits, temperature=config.temperature)
    scored: list[DebiasedLotCandidate] = []
    for item, prob in zip(intermediate, probs):
        cand = item["cand"]
        assert isinstance(cand, DispatchCandidate)
        scored.append(
            DebiasedLotCandidate(
                lot_id=cand.lot_id,
                bay_id=cand.bay_id,
                port_name=cand.port_name,
                species_latin=cand.species_latin,
                species_common=cand.species_common,
                origin_region=cand.origin_region,
                cut_form=cand.cut_form,
                grade=cand.grade,
                available_volume_m3=cand.available_volume_m3,
                unit_price_cny=cand.unit_price_cny,
                quarantine_action=cand.quarantine_action,
                fusion_score=float(item["fusion_score"]),
                pit_dispatch_rate=cand.pit_features.pit_dispatch_rate,
                raw_pit_ctr=cand.pit_features.pit_ctr,
                exposure_propensity=float(item["propensity"]),
                ips_weight=float(item["ips_w"]),
                debiased_ctr=float(item["debiased_ctr"]),
                bay_readiness_score=cand.pit_features.bay_readiness_score,
                composite_logit=float(item["logit"]),
                selection_probability=float(prob),
            )
        )

    scored.sort(key=lambda c: (-c.composite_logit, -c.fusion_score, c.lot_id))
    diagnostics: list[str] = []
    if guarded:
        diagnostics.append("Extreme logit range detected; max-shift numerical stability guard applied")

    return DebiasedRankingBatch(
        query_id=query_id,
        candidates=tuple(scored),
        log_partition=lse,
        probability_sum=sum(c.selection_probability for c in scored),
        numerical_guard_triggered=guarded,
        diagnostics=tuple(diagnostics),
    )
