"""Epic C AI model registry, System-1 decision gate, tiered extraction, and gold harness."""

from __future__ import annotations

from src.ai.decisions import DecisionGate, DecisionResult
from src.ai.embed import (
    DEFAULT_DIM,
    DEFAULT_MODEL_ID,
    EMBEDDINGS_FILENAME,
    EMBEDDINGS_MANIFEST_FILENAME,
    SYNONYM_GROUPS,
    GeminiEmbedder,
    LocalSemanticEmbedder,
    OllamaEmbedder,
    build_embedding_index,
    find_near_duplicates,
    get_embedder,
    render_near_duplicate_report,
    semantic_search,
)
from src.ai.extract import TieredOutcome, evaluate_tiered
from src.ai.gold import (
    DecisionLabels,
    ExpectedExtraction,
    GoldItem,
    build_gold_v1_from_db,
    compute_gold_sha256,
    evaluate_gold_harness,
    load_gold_set,
    redact_text,
    render_eval_report_markdown,
    write_eval_report,
    write_frozen_gold_set,
)
from src.ai.registry import (
    check_all_health,
    get_stage_policy,
    load_model_registry,
    select_extractors,
)

__all__ = [
    "DEFAULT_DIM",
    "DEFAULT_MODEL_ID",
    "DecisionGate",
    "DecisionLabels",
    "DecisionResult",
    "EMBEDDINGS_FILENAME",
    "EMBEDDINGS_MANIFEST_FILENAME",
    "ExpectedExtraction",
    "GeminiEmbedder",
    "GoldItem",
    "LocalSemanticEmbedder",
    "OllamaEmbedder",
    "SYNONYM_GROUPS",
    "TieredOutcome",
    "build_embedding_index",
    "build_gold_v1_from_db",
    "check_all_health",
    "compute_gold_sha256",
    "evaluate_gold_harness",
    "evaluate_tiered",
    "find_near_duplicates",
    "get_embedder",
    "get_stage_policy",
    "load_gold_set",
    "load_model_registry",
    "redact_text",
    "render_eval_report_markdown",
    "render_near_duplicate_report",
    "select_extractors",
    "semantic_search",
    "write_eval_report",
    "write_frozen_gold_set",
]
