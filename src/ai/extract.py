"""Tiered generative extraction and uncertainty/borderline escalation (Epic C3)."""

from __future__ import annotations

import inspect
import json
import os
import time
from urllib.parse import urlparse
import urllib.request
from typing import Any, Callable, Literal, Optional, Tuple

from google import genai
from pydantic import BaseModel, ConfigDict

from src import telemetry
from src.ai.decisions import DecisionGate
from src.ai.prompts import build_evaluation_prompt, clean_scholarship_text
from src.ai.registry import get_stage_policy, load_model_registry, select_extractors
from src.core import config, matcher


class TieredOutcome(BaseModel):
    """Structured outcome from System-1 gate + fast/strong generative extraction."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    route: Literal["reject", "accept", "escalate"]
    decision: Any | None = None
    extraction: matcher.OpportunityExtraction | None = None
    tier_used: Literal["system1_reject", "fast", "strong"]
    model_used: str = ""
    escalated: bool = False
    escalation_reason: str = ""
    error: str | None = None


def _attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _build_decision_hint(decision: Any, route: str) -> dict[str, Any] | None:
    if decision is None:
        return None
    return {
        "route": route,
        "qualified_prob": _attr_or_key(decision, "qualified_prob", None),
        "field_fit": _attr_or_key(decision, "field_fit", None),
        "fully_funded_prob": _attr_or_key(decision, "fully_funded_prob", None),
        "egypt_eligible_prob": _attr_or_key(decision, "egypt_eligible_prob", None),
        "gpa_clear_prob": _attr_or_key(decision, "gpa_clear_prob", None),
        "priority_score": _attr_or_key(decision, "priority_score", None),
    }


def _coerce_extraction(raw: Any) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str]]:
    if raw is None:
        return None, "Extractor returned None"
    if isinstance(raw, matcher.OpportunityExtraction):
        return raw, None
    if isinstance(raw, dict):
        try:
            return matcher.OpportunityExtraction.model_validate(raw), None
        except Exception as exc:
            return None, f"Invalid extraction dict: {exc}"
    if isinstance(raw, str):
        try:
            return matcher.OpportunityExtraction.model_validate_json(raw), None
        except Exception as exc:
            return None, f"Invalid extraction JSON: {exc}"
    return None, f"Unsupported extraction type: {type(raw).__name__}"


def _invoke_custom_extractor(
    fn: Callable[..., Any],
    cleaned_text: str,
    decision_hint: dict[str, Any] | None,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str], str]:
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if "decision_hint" in params or accepts_kwargs:
            result = fn(cleaned_text, decision_hint=decision_hint)
        else:
            result = fn(cleaned_text)
    except Exception as exc:
        return None, str(exc), getattr(fn, "__name__", "custom_extractor")

    model_name = getattr(fn, "__name__", "custom_extractor")
    if isinstance(result, tuple):
        if len(result) >= 2:
            opp_raw, err = result[0], result[1]
            if len(result) >= 3 and result[2]:
                model_name = str(result[2])
            if opp_raw is None:
                return None, str(err or "Extractor returned None"), model_name
            opp, coerce_err = _coerce_extraction(opp_raw)
            return opp, err or coerce_err, model_name
        if len(result) == 1:
            opp, coerce_err = _coerce_extraction(result[0])
            return opp, coerce_err, model_name
        return None, "Extractor returned empty tuple", model_name

    opp, coerce_err = _coerce_extraction(result)
    return opp, coerce_err, model_name


def _spec_models(spec: Any) -> list[str]:
    models = _attr_or_key(spec, "models", None)
    if isinstance(models, (list, tuple)) and models:
        return [str(m).strip() for m in models if str(m).strip()]
    single = _attr_or_key(spec, "model", None)
    if single and str(single).strip():
        return [str(single).strip()]
    return []


def _extract_with_groq_model(
    prompt: str,
    model_name: str,
    api_key: str,
    max_retries: int = 2,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str]]:
    if not matcher.HAS_GROQ:
        return None, "groq package not installed"
    try:
        from groq import Groq

        client = Groq(api_key=api_key)
    except Exception as exc:
        return None, f"Groq client init failed: {exc}"

    last_error = ""
    for attempt in range(max_retries):
        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        try:
            completion = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
            )
            usage = getattr(completion, "usage", None)
            prompt_tokens = matcher._safe_int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = matcher._safe_int(getattr(usage, "completion_tokens", 0) or 0)
            total_tokens = matcher._safe_int(getattr(usage, "total_tokens", 0) or 0) or (
                prompt_tokens + completion_tokens
            )
            raw_content = completion.choices[0].message.content if completion.choices else None
            content = matcher._strip_json_fences(raw_content)
            if not content:
                raise ValueError("Empty response content from Groq")
            extracted = matcher.OpportunityExtraction.model_validate_json(content)
            telemetry.record_llm_call(
                provider="groq",
                model=model_name,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                ok=True,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )
            return extracted, None
        except Exception as exc:
            last_error = str(exc)
            telemetry.record_llm_call(
                provider="groq",
                model=model_name,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                ok=False,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                error=last_error,
            )
            if matcher._is_rate_limit_error(last_error) or matcher._is_auth_or_model_error(last_error):
                return None, last_error
            if attempt < max_retries - 1:
                time.sleep(1.0)

    return None, last_error or "Groq fast extraction failed"


def _extract_with_gemini_models(
    prompt: str,
    candidate_models: list[str],
    api_key: str,
    max_retries: int = 2,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str], str]:
    import warnings

    warnings.filterwarnings("ignore", message=".*automatic function calling.*")
    try:
        client = genai.Client(api_key=api_key)
    except Exception as exc:
        return None, f"Gemini client init failed: {exc}", candidate_models[0] if candidate_models else ""

    last_error = ""
    last_model = candidate_models[0] if candidate_models else "gemini-2.5-flash"
    for model_name in candidate_models:
        last_model = model_name
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            prompt_tokens = 0
            completion_tokens = 0
            total_tokens = 0
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config={
                        "response_mime_type": "application/json",
                        "response_schema": matcher.OpportunityExtraction,
                    },
                )
                usage_meta = getattr(response, "usage_metadata", None)
                prompt_tokens = matcher._safe_int(getattr(usage_meta, "prompt_token_count", 0) or 0)
                completion_tokens = matcher._safe_int(
                    getattr(usage_meta, "candidates_token_count", 0) or 0
                )
                total_tokens = matcher._safe_int(getattr(usage_meta, "total_token_count", 0) or 0) or (
                    prompt_tokens + completion_tokens
                )
                raw_text = matcher._strip_json_fences(getattr(response, "text", None))
                if not raw_text:
                    raise ValueError(f"Empty response text from Gemini model {model_name}")
                extracted = matcher.OpportunityExtraction.model_validate_json(raw_text)
                telemetry.record_llm_call(
                    provider="gemini",
                    model=model_name,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )
                return extracted, None, model_name
            except Exception as exc:
                last_error = str(exc)
                telemetry.record_llm_call(
                    provider="gemini",
                    model=model_name,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    error=last_error,
                )
                if matcher._is_auth_or_model_error(last_error) and "404" not in last_error.lower():
                    return None, last_error, model_name
                if matcher._is_rate_limit_error(last_error):
                    if attempt < max_retries - 1:
                        time.sleep(2.0)
                        continue
                    break
                if "404" in last_error.lower() or "not found" in last_error.lower():
                    break
                if attempt < max_retries - 1:
                    time.sleep(1.0)
                    continue
                break

    return None, last_error or "Gemini fast extraction failed", last_model


def _extract_with_ollama_model(
    prompt: str,
    model_name: str,
    endpoint: str,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str]]:
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid HTTP URL scheme: {parsed.scheme!r}")

    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }
    req = urllib.request.Request(
        endpoint,
        json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    prompt_tokens = 0
    completion_tokens = 0
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            result = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(result, dict):
            prompt_tokens = matcher._safe_int(result.get("prompt_eval_count"))
            completion_tokens = matcher._safe_int(result.get("eval_count"))
        raw_content = ((result.get("message") or {}).get("content")) if isinstance(result, dict) else ""
        content = matcher._strip_json_fences(raw_content)
        if not content:
            raise ValueError("Empty response content from Ollama")
        extracted = matcher.OpportunityExtraction.model_validate_json(content)
        telemetry.record_llm_call(
            provider="ollama",
            model=model_name,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            ok=True,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )
        return extracted, None
    except Exception as exc:
        err = str(exc)
        telemetry.record_llm_call(
            provider="ollama",
            model=model_name,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            ok=False,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            error=err,
        )
        return None, err


def _run_registry_fast_extractors(
    cleaned_text: str,
    registry: Any,
    tier_name: str,
    decision_hint: dict[str, Any] | None,
    allow_ollama: bool,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str], str]:
    specs = select_extractors(tier_name, registry=registry) or []
    last_err: Optional[str] = None
    last_model = ""

    prompt_with_schema = build_evaluation_prompt(
        cleaned_text,
        include_schema=True,
        tier="fast",
        decision_hint=decision_hint,
    )
    prompt_no_schema = build_evaluation_prompt(
        cleaned_text,
        include_schema=False,
        tier="fast",
        decision_hint=decision_hint,
    )

    for spec in specs:
        if not _attr_or_key(spec, "enabled", True):
            continue
        provider = str(_attr_or_key(spec, "provider", "") or "").strip().lower()
        models = _spec_models(spec)
        if not models:
            continue

        if provider == "groq":
            keys = matcher.get_groq_keys()
            if not keys or not matcher.HAS_GROQ:
                last_err = "Groq keys or client unavailable"
                continue
            model_name = models[0]
            last_model = model_name
            for api_key in keys:
                opp, err = _extract_with_groq_model(prompt_with_schema, model_name, api_key)
                if opp is not None:
                    return opp, None, model_name
                last_err = err
                if not matcher._is_rate_limit_error(err) and not matcher._is_auth_or_model_error(err):
                    break

        elif provider == "gemini":
            keys = matcher.get_gemini_keys()
            if not keys:
                last_err = "Gemini keys unavailable"
                continue
            for api_key in keys:
                opp, err, used_model = _extract_with_gemini_models(prompt_no_schema, models, api_key)
                last_model = used_model
                if opp is not None:
                    return opp, None, used_model
                last_err = err
                if not matcher._is_rate_limit_error(err) and not matcher._is_auth_or_model_error(err):
                    break

        elif provider == "ollama":
            if not allow_ollama:
                continue
            env_var = str(_attr_or_key(spec, "endpoint_env", "") or "")
            endpoint = (os.getenv(env_var, "") if env_var else "") or str(
                _attr_or_key(spec, "default_endpoint", "http://localhost:11434/api/chat")
            )
            model_name = models[0]
            last_model = model_name
            opp, err = _extract_with_ollama_model(prompt_with_schema, model_name, endpoint)
            if opp is not None:
                return opp, None, model_name
            last_err = err

    return None, last_err or "No fast extractors succeeded", last_model


def _default_strong_model_name(registry: Any, allow_ollama: bool) -> str:
    if allow_ollama and getattr(config, "USE_OLLAMA", False):
        return str(getattr(config, "OLLAMA_MODEL", "llama3.1"))
    specs = select_extractors("strong_extractors", registry=registry) or []
    for spec in specs:
        if _attr_or_key(spec, "enabled", True):
            models = _spec_models(spec)
            if models:
                return models[0]
    return str(getattr(config, "GROQ_MODEL", "openai/gpt-oss-120b"))


def _run_strong_extractor(
    cleaned_text: str,
    registry: Any,
    decision_hint: dict[str, Any] | None,
    strong_extract_fn: Callable[..., Any] | None,
    allow_ollama: bool,
) -> Tuple[Optional[matcher.OpportunityExtraction], Optional[str], str]:
    if strong_extract_fn is not None:
        return _invoke_custom_extractor(strong_extract_fn, cleaned_text, decision_hint)

    opp, err = matcher.evaluate_opportunity(cleaned_text, allow_ollama=allow_ollama)
    model_name = _default_strong_model_name(registry, allow_ollama=allow_ollama)
    return opp, err, model_name


def evaluate_tiered(
    message_text: str,
    stage: str = "backlog_eval",
    registry: Any | None = None,
    gate: DecisionGate | Any | None = None,
    fast_extract_fn: Callable[..., Any] | None = None,
    strong_extract_fn: Callable[..., Any] | None = None,
    allow_ollama: bool | None = None,
) -> TieredOutcome:
    """Evaluate an opportunity via System-1 gate -> fast extractor -> strong escalation."""
    reg = registry if registry is not None else load_model_registry()
    policy = get_stage_policy(stage, registry=reg)
    cleaned_text = clean_scholarship_text(message_text)

    effective_allow_ollama = (
        bool(allow_ollama)
        if allow_ollama is not None
        else bool(_attr_or_key(policy, "allow_ollama", True))
    )
    use_gate = bool(_attr_or_key(policy, "use_decision_gate", True))
    second_opinion = bool(_attr_or_key(policy, "second_opinion_on_uncertainty", False))
    fast_tier_name = str(_attr_or_key(policy, "fast_tier", "fast_extractors") or "fast_extractors")

    # Step 1: System-1 Decision Gate
    decision: Any | None = None
    if use_gate:
        active_gate = gate if gate is not None else DecisionGate(registry=reg)
        decision = active_gate.decide(cleaned_text, use_second_opinion=second_opinion)
        route = str(_attr_or_key(decision, "route", "escalate") or "escalate").lower()
        if route not in ("reject", "accept", "escalate"):
            route = "escalate"
    else:
        route = "escalate"

    # Step 2: Zero-generative-call reject short-circuit
    if route == "reject":
        return TieredOutcome(
            route="reject",
            decision=decision,
            extraction=None,
            tier_used="system1_reject",
            model_used=str(_attr_or_key(decision, "model", "") or ""),
            escalated=False,
            escalation_reason="",
            error=None,
        )

    decision_hint = _build_decision_hint(decision, route)

    # Step 3: Direct escalation on uncertainty or disabled gate
    if route == "escalate":
        strong_opp, strong_err, strong_model = _run_strong_extractor(
            cleaned_text,
            reg,
            decision_hint,
            strong_extract_fn,
            effective_allow_ollama,
        )
        return TieredOutcome(
            route="escalate",
            decision=decision,
            extraction=strong_opp,
            tier_used="strong",
            model_used=strong_model,
            escalated=True,
            escalation_reason="decision_uncertainty",
            error=strong_err,
        )

    # Step 4: Fast extractor with borderline/failure escalation to strong tier
    if fast_extract_fn is not None:
        fast_opp, fast_err, fast_model = _invoke_custom_extractor(
            fast_extract_fn, cleaned_text, decision_hint
        )
    else:
        fast_opp, fast_err, fast_model = _run_registry_fast_extractors(
            cleaned_text,
            reg,
            fast_tier_name,
            decision_hint,
            effective_allow_ollama,
        )

    thresholds = _attr_or_key(reg, "thresholds")
    band = _attr_or_key(thresholds, "escalate_score_band", [45, 78]) or [45, 78]
    band_lo = int(band[0]) if len(band) >= 1 else 45
    band_hi = int(band[1]) if len(band) >= 2 else 78

    needs_escalation = (
        fast_opp is None
        or fast_err is not None
        or (band_lo <= int(fast_opp.match_score) <= band_hi)
    )
    if needs_escalation:
        strong_opp, strong_err, strong_model = _run_strong_extractor(
            cleaned_text,
            reg,
            decision_hint,
            strong_extract_fn,
            effective_allow_ollama,
        )
        return TieredOutcome(
            route="accept",
            decision=decision,
            extraction=strong_opp,
            tier_used="strong",
            model_used=strong_model,
            escalated=True,
            escalation_reason="fast_failure_or_borderline",
            error=strong_err,
        )

    return TieredOutcome(
        route="accept",
        decision=decision,
        extraction=fast_opp,
        tier_used="fast",
        model_used=fast_model,
        escalated=False,
        escalation_reason="",
        error=None,
    )
