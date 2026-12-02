"""YAML-backed model registry, stage routing policies, and backend health checks."""

from __future__ import annotations

import inspect
import os
from pathlib import Path
import socket
from typing import Any, Callable
from urllib.parse import urlparse

from pydantic import BaseModel, Field
import yaml

try:
    from src.core import config
except ImportError:  # pragma: no cover - fallback when src/ is on sys.path directly
    from core import config  # type: ignore[no-redef]


class DecisionModelSpec(BaseModel):
    """Configuration for a System-1 decision/triage backend."""

    name: str
    backend: str
    model: str
    endpoint_env: str = ""
    default_endpoint: str = ""
    api_key_env: str = ""
    timeout_s: float = 8.0
    cost_per_1k_tokens: float = 0.0
    enabled: bool = True

    def resolved_endpoint(self) -> str:
        """Return endpoint from environment override or default_endpoint."""
        if self.endpoint_env:
            override = os.getenv(self.endpoint_env, "").strip()
            if override:
                return override
        return (self.default_endpoint or "").strip()


class ExtractorSpec(BaseModel):
    """Configuration for a System-2 generative extraction backend."""

    name: str
    provider: str
    model: str = ""
    models: list[str] = Field(default_factory=list)
    api_key_env: str = ""
    endpoint_env: str = ""
    default_endpoint: str = ""
    cost_per_1k_prompt: float = 0.0
    cost_per_1k_completion: float = 0.0
    enabled: bool = True

    def candidate_models(self) -> list[str]:
        """Return ordered, deduplicated list of candidate model names."""
        seen: set[str] = set()
        out: list[str] = []
        for raw in [self.model, *self.models]:
            cleaned = (raw or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out

    def resolved_endpoint(self) -> str:
        """Return endpoint from environment override or default_endpoint."""
        if self.endpoint_env:
            override = os.getenv(self.endpoint_env, "").strip()
            if override:
                return override
        return (self.default_endpoint or "").strip()


class ThresholdConfig(BaseModel):
    """Calibration and routing thresholds for System-1 triage."""

    reject_max_prob: float = 0.25
    accept_min_prob: float = 0.70
    uncertainty_band: tuple[float, float] = (0.25, 0.70)
    false_negative_budget: float = 0.02
    temperature: float = 1.15
    escalate_score_band: tuple[int, int] = (45, 78)


class StageRoutingPolicy(BaseModel):
    """Per-stage routing rules between System-1 and generative tiers."""

    use_decision_gate: bool = True
    second_opinion_on_uncertainty: bool = False
    fast_tier: str = "fast_extractors"
    strong_tier: str = "strong_extractors"
    allow_ollama: bool = True


class ModelsConfig(BaseModel):
    """Root schema for config/models.yaml."""

    version: int = 1
    thresholds: ThresholdConfig = Field(default_factory=ThresholdConfig)
    decision_tier: list[DecisionModelSpec] = Field(default_factory=list)
    generative_tier: dict[str, list[ExtractorSpec]] = Field(default_factory=dict)
    routing: dict[str, StageRoutingPolicy] = Field(default_factory=dict)


def _default_models_config() -> ModelsConfig:
    """Built-in fallback registry matching config/models.yaml."""
    return ModelsConfig(
        version=1,
        thresholds=ThresholdConfig(
            reject_max_prob=0.25,
            accept_min_prob=0.70,
            uncertainty_band=(0.25, 0.70),
            false_negative_budget=0.02,
            temperature=1.15,
            escalate_score_band=(45, 78),
        ),
        decision_tier=[
            DecisionModelSpec(
                name="laya_local",
                backend="laya_http",
                model="laya",
                endpoint_env="LAYA_API_URL",
                default_endpoint="http://localhost:11434/api/chat",
                api_key_env="",
                timeout_s=8.0,
                cost_per_1k_tokens=0.0,
                enabled=True,
            ),
            DecisionModelSpec(
                name="kev_local",
                backend="systemone_http",
                model="kev-4b",
                endpoint_env="KEV_API_URL",
                default_endpoint="http://localhost:8000/v1/systemone",
                api_key_env="",
                timeout_s=10.0,
                cost_per_1k_tokens=0.0,
                enabled=False,
            ),
            DecisionModelSpec(
                name="jev_api",
                backend="systemone_http",
                model="typesafe/jev-1.13",
                endpoint_env="JEV_API_URL",
                default_endpoint="https://api.typesafe.ai/v1/systemone",
                api_key_env="TYPESAFE_API_KEY",
                timeout_s=10.0,
                cost_per_1k_tokens=0.0002,
                enabled=True,
            ),
            DecisionModelSpec(
                name="calibrated_heuristic",
                backend="local_calibrated",
                model="heuristic-v1",
                endpoint_env="",
                default_endpoint="",
                api_key_env="",
                timeout_s=1.0,
                cost_per_1k_tokens=0.0,
                enabled=True,
            ),
        ],
        generative_tier={
            "fast_extractors": [
                ExtractorSpec(
                    name="groq_fast",
                    provider="groq",
                    model="llama-3.1-8b-instant",
                    api_key_env="GROQ_API_KEY",
                    cost_per_1k_prompt=0.00005,
                    cost_per_1k_completion=0.00008,
                    enabled=True,
                ),
                ExtractorSpec(
                    name="gemini_flash",
                    provider="gemini",
                    models=["gemini-2.5-flash", "gemini-2.0-flash"],
                    api_key_env="GEMINI_API_KEY",
                    cost_per_1k_prompt=0.00010,
                    cost_per_1k_completion=0.00040,
                    enabled=True,
                ),
            ],
            "strong_extractors": [
                ExtractorSpec(
                    name="groq_120b",
                    provider="groq",
                    model="openai/gpt-oss-120b",
                    api_key_env="GROQ_API_KEY",
                    cost_per_1k_prompt=0.00059,
                    cost_per_1k_completion=0.00079,
                    enabled=True,
                ),
                ExtractorSpec(
                    name="gemini_fallback",
                    provider="gemini",
                    models=["gemini-2.5-flash", "gemini-2.0-flash", "gemini-3-flash-preview"],
                    api_key_env="GEMINI_API_KEY",
                    cost_per_1k_prompt=0.00015,
                    cost_per_1k_completion=0.00060,
                    enabled=True,
                ),
                ExtractorSpec(
                    name="ollama_local",
                    provider="ollama",
                    model="llama3.1",
                    endpoint_env="OLLAMA_API_URL",
                    default_endpoint="http://localhost:11434/api/chat",
                    cost_per_1k_prompt=0.0,
                    cost_per_1k_completion=0.0,
                    enabled=False,
                ),
            ],
        },
        routing={
            "backlog_eval": StageRoutingPolicy(
                use_decision_gate=True,
                second_opinion_on_uncertainty=False,
                fast_tier="fast_extractors",
                strong_tier="strong_extractors",
                allow_ollama=True,
            ),
            "deep_eval": StageRoutingPolicy(
                use_decision_gate=True,
                second_opinion_on_uncertainty=True,
                fast_tier="fast_extractors",
                strong_tier="strong_extractors",
                allow_ollama=False,
            ),
            "manual_url": StageRoutingPolicy(
                use_decision_gate=False,
                second_opinion_on_uncertainty=False,
                fast_tier="strong_extractors",
                strong_tier="strong_extractors",
                allow_ollama=True,
            ),
        },
    )


def resolve_models_config_path(path: str | Path | None = None) -> Path:
    """Resolve models.yaml path (explicit > HUNTER_MODELS_CONFIG > <PROJECT_ROOT>/config/models.yaml)."""
    if path is not None and str(path).strip():
        return Path(path)
    env_path = os.getenv("HUNTER_MODELS_CONFIG", "").strip()
    if env_path:
        return Path(env_path)
    base_dir = Path(getattr(config, "BASE_DIR", Path(__file__).resolve().parents[2]))
    return base_dir / "config" / "models.yaml"


def load_model_registry(path: str | Path | None = None) -> ModelsConfig:
    """Load and validate models.yaml, falling back cleanly when path is None and file is absent."""
    resolved = resolve_models_config_path(path)
    if not resolved.exists():
        if path is None:
            return _default_models_config()
        raise FileNotFoundError(f"Models config file not found: {resolved}")

    raw_text = resolved.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text) or {}
    return ModelsConfig.model_validate(parsed)


def get_stage_policy(stage: str, registry: ModelsConfig | None = None) -> StageRoutingPolicy:
    """Return routing policy for a pipeline stage, falling back to defaults."""
    reg = registry if registry is not None else load_model_registry()
    return reg.routing.get(stage, StageRoutingPolicy())


def select_decision_backends(registry: ModelsConfig | None = None) -> list[DecisionModelSpec]:
    """Return enabled System-1 decision backends in configured priority order."""
    reg = registry if registry is not None else load_model_registry()
    return [spec for spec in reg.decision_tier if spec.enabled]


def select_extractors(
    tier: str = "strong_extractors",
    registry: ModelsConfig | None = None,
) -> list[ExtractorSpec]:
    """Return enabled generative extractors for fast or strong tiers."""
    reg = registry if registry is not None else load_model_registry()
    aliases = {
        "fast": "fast_extractors",
        "fast_extractors": "fast_extractors",
        "strong": "strong_extractors",
        "strong_extractors": "strong_extractors",
    }
    tier_key = aliases.get((tier or "").strip(), (tier or "").strip())
    specs = reg.generative_tier.get(tier_key, [])
    return [spec for spec in specs if spec.enabled]


def _has_api_key(api_key_env: str) -> bool:
    """Check singular or pooled plural API key env vars."""
    if not api_key_env:
        return True
    if os.getenv(api_key_env, "").strip():
        return True
    if os.getenv(f"{api_key_env}S", "").strip():
        return True
    return False


def _invoke_probe(
    probe_fn: Callable[..., Any],
    spec: DecisionModelSpec | ExtractorSpec,
    timeout_s: float,
) -> tuple[bool, str, str]:
    """Invoke a user-supplied probe callback without propagating exceptions."""
    try:
        sig = inspect.signature(probe_fn)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values())
        if has_varargs or len(params) >= 2:
            res = probe_fn(spec, timeout_s)
        elif len(params) == 1:
            res = probe_fn(spec)
        else:
            res = probe_fn()
    except Exception as exc:  # pragma: no cover - defensive guard
        return False, "error", f"probe failed: {exc}"

    if isinstance(res, dict):
        ok = bool(res.get("ok", False))
        status = str(res.get("status") or ("ok" if ok else "unreachable"))
        detail = str(res.get("detail") or "")
        return ok, status, detail
    if isinstance(res, tuple) and len(res) >= 2:
        ok = bool(res[0])
        detail = str(res[1])
        return ok, ("ok" if ok else "unreachable"), detail
    ok = bool(res)
    return ok, ("ok" if ok else "unreachable"), ("probe ok" if ok else "probe returned False")


def _tcp_probe(endpoint: str, timeout_s: float) -> tuple[bool, str, str]:
    """Non-destructive TCP reachability probe for HTTP(S) endpoints."""
    parsed = urlparse(endpoint)
    host = parsed.hostname
    if not host:
        return False, "invalid_endpoint", f"invalid endpoint URL: {endpoint}"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=max(0.05, float(timeout_s))):
            return True, "ok", f"reachable: {endpoint}"
    except OSError as exc:
        return False, "unreachable", f"endpoint unreachable ({endpoint}): {exc}"


def check_backend_health(
    spec: DecisionModelSpec | ExtractorSpec,
    timeout_s: float = 2.0,
    probe_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Perform a non-throwing health check on a decision or extractor backend."""
    backend_or_provider = spec.backend if isinstance(spec, DecisionModelSpec) else spec.provider

    if not spec.enabled:
        return {
            "name": spec.name,
            "backend_or_provider": backend_or_provider,
            "enabled": False,
            "ok": False,
            "status": "disabled",
            "detail": "disabled in registry",
        }

    if backend_or_provider == "local_calibrated":
        return {
            "name": spec.name,
            "backend_or_provider": backend_or_provider,
            "enabled": True,
            "ok": True,
            "status": "ok",
            "detail": "in-process calibrated classifier ready",
        }

    if spec.api_key_env and not _has_api_key(spec.api_key_env):
        return {
            "name": spec.name,
            "backend_or_provider": backend_or_provider,
            "enabled": True,
            "ok": False,
            "status": "missing_api_key",
            "detail": f"missing environment variable: {spec.api_key_env}",
        }

    endpoint = spec.resolved_endpoint()
    if probe_fn is not None:
        ok, status, detail = _invoke_probe(probe_fn, spec, timeout_s)
        return {
            "name": spec.name,
            "backend_or_provider": backend_or_provider,
            "enabled": True,
            "ok": ok,
            "status": status,
            "detail": detail,
        }

    if endpoint:
        ok, status, detail = _tcp_probe(endpoint, timeout_s=timeout_s)
        return {
            "name": spec.name,
            "backend_or_provider": backend_or_provider,
            "enabled": True,
            "ok": ok,
            "status": status,
            "detail": detail,
        }

    return {
        "name": spec.name,
        "backend_or_provider": backend_or_provider,
        "enabled": True,
        "ok": True,
        "status": "ok",
        "detail": f"API key configured ({spec.api_key_env})" if spec.api_key_env else "ready",
    }


def check_all_health(
    registry: ModelsConfig | None = None,
    probe_fn: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Run non-throwing health checks across all configured decision and generative backends."""
    reg = registry if registry is not None else load_model_registry()
    results: list[dict[str, Any]] = []
    for spec in reg.decision_tier:
        results.append(check_backend_health(spec, probe_fn=probe_fn))
    for tier_specs in reg.generative_tier.values():
        for spec in tier_specs:
            results.append(check_backend_health(spec, probe_fn=probe_fn))
    return results
