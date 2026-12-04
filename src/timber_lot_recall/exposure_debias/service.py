"""Service facade for M5 exposure_debias."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.exposure_debias.contracts import (
    DebiasConfig,
    DebiasedRankingBatch,
)
from timber_lot_recall.exposure_debias.propensity_ranker import (
    rank_with_ips_and_softmax,
    stable_logsumexp,
    stable_softmax,
)
from timber_lot_recall.vector_bm25_mix.contracts import HybridRecallBatch
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary


class ExposureDebiasService:
    """Applies IPS hall-position debiasing and overflow-safe Softmax calibration."""

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        cfg = (policy or {}).get("exposure_debias", {})
        fw = cfg.get("feature_weights", {})
        self.config = DebiasConfig(
            ips_decay_alpha=float(cfg.get("ips_decay_alpha", 0.72)),
            ips_min_propensity=float(cfg.get("ips_min_propensity", 0.08)),
            ips_max_weight=float(cfg.get("ips_max_weight", 4.5)),
            temperature=float(cfg.get("temperature", 1.0)),
            w_fusion=float(fw.get("fusion_score", 0.46)),
            w_pit_dispatch=float(fw.get("pit_dispatch_rate", 0.24)),
            w_pit_ctr_debiased=float(fw.get("pit_ctr_debiased", 0.18)),
            w_bay_readiness=float(fw.get("bay_readiness_score", 0.12)),
        )

    def score_candidates(
        self,
        recall_batch: HybridRecallBatch,
        dispatch_summary: DispatchFilterSummary,
        logit_scale: float = 1.0,
    ) -> DebiasedRankingBatch:
        hits_by_lot = {hit.lot_id: hit for hit in recall_batch.hits}
        return rank_with_ips_and_softmax(
            query_id=recall_batch.query_id,
            recall_hits_by_lot=hits_by_lot,
            dispatch_candidates=list(dispatch_summary.eligible_candidates),
            config=self.config,
            logit_scale=logit_scale,
        )

    def calibrate_logits(
        self, logits: list[float], temperature: float | None = None
    ) -> dict[str, Any]:
        temp = self.config.temperature if temperature is None else float(temperature)
        probs, lse, guarded = stable_softmax(logits, temperature=temp)
        return {
            "probabilities": probs,
            "log_partition": lse,
            "logsumexp_raw": stable_logsumexp(logits),
            "probability_sum": sum(probs),
            "numerical_guard_triggered": guarded,
        }
