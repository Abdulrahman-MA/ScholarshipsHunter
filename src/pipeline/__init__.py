"""Modular 5-stage scholarship discovery, evaluation, persistence, and export pipeline."""

from __future__ import annotations

from src.pipeline.evaluate import TRANSIENT_ERROR_TOKENS, evaluate_backlog, has_ai_backend
from src.pipeline.export import run_export
from src.pipeline.hydrate import hydrate_message
from src.pipeline.ingest import PIPELINE_SPECS, PipelineSpec, run_ingest, run_pipeline, stream_output
from src.pipeline.persist import (
    collect_msg_keys,
    enrich_application_link,
    flush_evaluated_batch,
    is_aggregator_url,
)

__all__ = [
    "PIPELINE_SPECS",
    "PipelineSpec",
    "TRANSIENT_ERROR_TOKENS",
    "collect_msg_keys",
    "enrich_application_link",
    "evaluate_backlog",
    "flush_evaluated_batch",
    "has_ai_backend",
    "hydrate_message",
    "is_aggregator_url",
    "run_export",
    "run_ingest",
    "run_pipeline",
    "stream_output",
]
