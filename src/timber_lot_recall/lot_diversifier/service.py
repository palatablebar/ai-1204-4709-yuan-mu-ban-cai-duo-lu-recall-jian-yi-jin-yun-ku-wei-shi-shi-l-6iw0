"""Service facade for M6 lot_diversifier with revision-keyed SQLite recall cache."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.core.yard_vault import YardVault
from timber_lot_recall.exposure_debias.contracts import DebiasedRankingBatch
from timber_lot_recall.lot_diversifier.contracts import (
    DiversifiedRecallResult,
    DiversifyConfig,
)
from timber_lot_recall.lot_diversifier.window_reranker import (
    classify_recall_status,
    compute_origin_entropy,
    rerank_with_sliding_window,
)
from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery


class LotDiversifierService:
    """Applies sliding-window diversity reranking and automatic revision-keyed cache invalidation."""

    def __init__(self, vault: YardVault, policy: dict[str, Any] | None = None) -> None:
        self.vault = vault
        cfg = (policy or {}).get("diversifier", {})
        self.config = DiversifyConfig(
            window_size=int(cfg.get("window_size", 3)),
            max_per_origin_in_window=int(cfg.get("max_per_origin_in_window", 1)),
            max_per_species_grade_in_window=int(cfg.get("max_per_species_grade_in_window", 1)),
            diversity_penalty=float(cfg.get("diversity_penalty", 0.18)),
            cache_ttl_seconds=int(cfg.get("cache_ttl_seconds", 3600)),
        )

    def lookup_cached_result(self, query: ParsedSourcingQuery) -> DiversifiedRecallResult | None:
        snap = self.vault.get_state_snapshot()
        cached = self.vault.get_valid_cache(
            query_signature=query.query_signature,
            state_digest=snap.state_digest,
        )
        if cached is None:
            return None
        return DiversifiedRecallResult.from_cached_dict(cached)

    def diversify_and_cache(
        self,
        query: ParsedSourcingQuery,
        debiased_batch: DebiasedRankingBatch,
        recalled_count: int,
        rejection_counts: dict[str, int],
        use_cache: bool = True,
    ) -> DiversifiedRecallResult:
        snap = self.vault.get_state_snapshot()
        if use_cache:
            cached = self.vault.get_valid_cache(query.query_signature, snap.state_digest)
            if cached is not None:
                return DiversifiedRecallResult.from_cached_dict(cached)

        items = rerank_with_sliding_window(
            candidates=list(debiased_batch.candidates),
            top_k=query.top_k,
            config=self.config,
        )
        unique_origins, entropy = compute_origin_entropy(items)
        status_code, status_notes = classify_recall_status(
            released_count=len(items),
            recalled_count=recalled_count,
            rejection_counts=rejection_counts,
            requested_top_k=query.top_k,
            parse_degraded=query.diagnostics.degraded,
        )
        all_notes = tuple(status_notes + list(debiased_batch.diagnostics))
        result = DiversifiedRecallResult(
            query_id=query.query_id,
            query_signature=query.query_signature,
            status_code=status_code,
            state_digest=snap.state_digest,
            embargo_revision=snap.embargo_revision,
            yard_revision=snap.yard_revision,
            cache_hit=False,
            items=tuple(items),
            unique_origin_count=unique_origins,
            origin_entropy=entropy,
            notes=all_notes,
        )
        if use_cache:
            self.vault.put_cache(
                query_signature=query.query_signature,
                snapshot=snap,
                payload=result.to_dict(),
                now_epoch=query.query_ts_epoch,
            )
        return result
