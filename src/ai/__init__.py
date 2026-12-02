"""Epic C AI model registry, System-1 decision gate, tiered extraction, and gold harness."""

from __future__ import annotations

from src.ai.decisions import DecisionGate, DecisionResult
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
    "DecisionGate",
    "DecisionLabels",
    "DecisionResult",
    "ExpectedExtraction",
    "GoldItem",
    "TieredOutcome",
    "build_gold_v1_from_db",
    "check_all_health",
    "compute_gold_sha256",
    "evaluate_gold_harness",
    "evaluate_tiered",
    "get_stage_policy",
    "load_gold_set",
    "load_model_registry",
    "redact_text",
    "render_eval_report_markdown",
    "select_extractors",
    "write_eval_report",
    "write_frozen_gold_set",
]
