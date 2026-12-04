"""M2 vector_bm25_mix: Dual-channel BM25F + physical-vector recall with scale-invariant RRF fusion."""

from timber_lot_recall.vector_bm25_mix.contracts import (
    ChannelScores,
    FusionConfig,
    HybridRecallBatch,
    HybridRecallHit,
)
from timber_lot_recall.vector_bm25_mix.service import VectorBM25MixService

__all__ = [
    "ChannelScores",
    "FusionConfig",
    "HybridRecallBatch",
    "HybridRecallHit",
    "VectorBM25MixService",
]
