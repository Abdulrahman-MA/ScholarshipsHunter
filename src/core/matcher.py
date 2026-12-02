from __future__ import annotations

import json
import os
import re
import time
from typing import Any, List, Optional, Tuple

from google import genai
from pydantic import BaseModel, Field, model_validator

from . import config
from . import dates

if __package__ and __package__.startswith("src."):
    from .. import telemetry
else:
    try:
        from src import telemetry
    except ImportError:
        import telemetry

try:
    from groq import Groq

    HAS_GROQ = True
except ImportError:
    HAS_GROQ = False


class OpportunityExtraction(BaseModel):
    match_score: int = Field(description="Score from 0 to 100 based on fit to the Applicant Profile.")
    category: str = Field(
        description="One of: Red (disqualified), Yellow (maybe/requires effort), Green (perfect fit)"
    )
    opportunity_title: str = Field(description="Name of the scholarship or position")
    opportunity_type: str = Field(description="E.g., MSc, PhD, Postdoc, Internship, Short Course")
    institution_or_country: str = Field(description="University or country offering it")
    deadline: str = Field(description="Deadline in YYYY-MM-DD, 'Rolling', 'Closed', or 'Unspecified'")
    funding_status: str = Field(description="E.g., Fully Funded, Partially Funded, Self Funded")
    fields_of_study: list[str] = Field(description="List of eligible fields")
    application_link: str = Field(
        description="Official university/program portal URL or contact email if present, else 'Unspecified'"
    )
    reasoning: str = Field(description="Brief 2-sentence rationale for the score")
    action_items: str = Field(description="Immediate next step")

    @model_validator(mode="after")
    def _normalize_fields(self) -> "OpportunityExtraction":
        self.deadline = dates.normalize_deadline(self.deadline)
        self.match_score = max(0, min(100, int(self.match_score)))
        if self.match_score >= 75:
            self.category = "Green"
        elif self.match_score >= 50:
            self.category = "Yellow"
        else:
            self.category = "Red"
        return self


_active_groq_idx = 0
_active_gemini_idx = 0


def mask_key(k: str) -> str:
    if not k or len(k) < 8:
        return "invalid_key"
    return f"{k[:4]}...{k[-4:]}"


def get_groq_keys() -> List[str]:
    keys = getattr(config, "GROQ_API_KEYS", None)
    if keys and isinstance(keys, list):
        return [k.strip() for k in keys if k and k.strip()]
    single = getattr(config, "GROQ_API_KEY", None) or os.getenv("GROQ_API_KEY")
    return [single.strip()] if single and single.strip() else []


def get_gemini_keys() -> List[str]:
    keys = getattr(config, "GEMINI_API_KEYS", None)
    if keys and isinstance(keys, list):
        return [k.strip() for k in keys if k and k.strip()]
    single = getattr(config, "GEMINI_API_KEY", None) or os.getenv("GEMINI_API_KEY")
    return [single.strip()] if single and single.strip() else []


def _get_prompts_module():
    """Lazily import prompts module to avoid src.ai.__init__ <-> matcher circular import."""
    if __package__ and __package__.startswith("src."):
        from ..ai import prompts as _prompts
        return _prompts
    try:
        from src.ai import prompts as _prompts
        return _prompts
    except ImportError:
        from ai import prompts as _prompts
        return _prompts


def clean_scholarship_text(text: str, max_chars: int = 10000) -> str:
    return _get_prompts_module().clean_scholarship_text(text, max_chars=max_chars)


def build_evaluation_prompt(
    message_text: str,
    include_schema: bool = True,
    *,
    tier: str = "strong",
    decision_hint: dict[str, Any] | None = None,
) -> str:
    schema = OpportunityExtraction.model_json_schema() if include_schema else None
    profile_text = getattr(config, "APPLICANT_PROFILE", None)
    return _get_prompts_module().build_evaluation_prompt(
        message_text,
        include_schema=include_schema,
        schema=schema,
        profile_text=profile_text,
        tier=tier,
        decision_hint=decision_hint,
    )


def _resolve_default_groq_model() -> str:
    configured = getattr(config, "GROQ_MODEL", None)
    if configured:
        return str(configured)
    try:
        if __package__ and __package__.startswith("src."):
            from ..ai import registry as _registry
        else:
            try:
                from src.ai import registry as _registry
            except ImportError:
                from ai import registry as _registry
        for spec in _registry.select_extractors("strong_extractors"):
            if getattr(spec, "provider", "").lower() == "groq":
                models = spec.candidate_models()
                if models:
                    return models[0]
    except Exception:
        pass
    return "openai/gpt-oss-120b"


def evaluate_opportunity_tiered(
    message_text: str,
    stage: str = "backlog_eval",
    allow_ollama: bool = True,
    **kwargs: Any,
):
    """Evaluate an opportunity via System-1 gate and fast/strong tiered extraction."""
    if __package__ and __package__.startswith("src."):
        from ..ai import extract as _extract
    else:
        try:
            from src.ai import extract as _extract
        except ImportError:
            from ai import extract as _extract

    return _extract.evaluate_tiered(
        message_text,
        stage=stage,
        allow_ollama=allow_ollama,
        **kwargs,
    )


def _strip_json_fences(raw: str | None) -> str:
    content = (raw or "").strip()
    if not content:
        return ""
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", content, re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return content


def _is_rate_limit_error(err: str | None) -> bool:
    low = (err or "").lower()
    return any(tok in low for tok in ("429", "503", "quota", "rate limit", "rate_limit", "too many requests", "overloaded"))


def _is_auth_or_model_error(err: str | None) -> bool:
    low = (err or "").lower()
    return any(tok in low for tok in ("401", "403", "invalid_api_key", "api_key_invalid", "404", "not found", "model_not_found"))


def evaluate_opportunity(
    message_text: str, max_retries: int = 2, allow_ollama: bool = True
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    global _active_groq_idx, _active_gemini_idx

    message_text = clean_scholarship_text(message_text)

    if allow_ollama and getattr(config, "USE_OLLAMA", False):
        print("  [Matcher] Engine: Local Ollama")
        return evaluate_with_ollama(message_text, max_retries)

    groq_keys = get_groq_keys()
    gemini_keys = get_gemini_keys()
    saw_quota_exhaustion = False
    last_non_quota_err: Optional[str] = None

    if groq_keys and HAS_GROQ:
        num_keys = len(groq_keys)
        for attempt_offset in range(num_keys):
            idx = (_active_groq_idx + attempt_offset) % num_keys
            api_key = groq_keys[idx]

            print(f"  [AI Engine] Groq LPU 120B | Key {idx + 1}/{num_keys} ({mask_key(api_key)})")
            opp, err = evaluate_with_groq(message_text, api_key, max_retries=max_retries)

            if opp:
                _active_groq_idx = idx
                print(
                    f"  [Match Result] Score: {opp.match_score}/100 [{opp.category}] | "
                    f"Title: {opp.opportunity_title[:50]}"
                )
                time.sleep(1.5)
                return opp, None

            if _is_rate_limit_error(err):
                saw_quota_exhaustion = True
                print(f"  [!] Groq Key {idx + 1}/{num_keys} ({mask_key(api_key)}) hit daily/minute quota.")
                if attempt_offset < num_keys - 1:
                    print("  Cycling to next available Groq key...")
                continue

            last_non_quota_err = err
            print(f"  [!] Groq evaluation error: {err}")
            if not _is_auth_or_model_error(err):
                # Deterministic content/validation error: do not burn remaining keys on identical input.
                break

        if saw_quota_exhaustion:
            print("  [!] Groq keys exhausted. Cascading to Gemini API...")

    if gemini_keys:
        num_gemini = len(gemini_keys)
        for g_offset in range(num_gemini):
            g_idx = (_active_gemini_idx + g_offset) % num_gemini
            api_key = gemini_keys[g_idx]

            print(f"  [AI Engine] Gemini Fallback | Key {g_idx + 1}/{num_gemini} ({mask_key(api_key)})")
            opp, err = evaluate_with_gemini(message_text, api_key, max_retries=max_retries)

            if opp:
                _active_gemini_idx = g_idx
                print(
                    f"  [Match Result] Score: {opp.match_score}/100 [{opp.category}] | "
                    f"Title: {opp.opportunity_title[:50]}"
                )
                time.sleep(1.5)
                return opp, None

            if _is_rate_limit_error(err):
                saw_quota_exhaustion = True
                print(f"  [!] Gemini Key {g_idx + 1}/{num_gemini} reached rate limit. Cycling...")
                continue

            last_non_quota_err = err
            if not _is_auth_or_model_error(err):
                return None, err or "Gemini evaluation failed."

        if saw_quota_exhaustion:
            return None, "All Groq and Gemini API keys exhausted."
        return None, last_non_quota_err or "Evaluation failed across configured API keys."

    if last_non_quota_err and not saw_quota_exhaustion:
        return None, last_non_quota_err
    if saw_quota_exhaustion:
        return None, "All Groq and Gemini API keys exhausted."
    return None, "No API keys configured."


def _safe_int(val: object) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        try:
            return max(0, int(val))
        except (TypeError, ValueError):
            return 0
    if isinstance(val, str):
        try:
            return max(0, int(float(val.strip())))
        except (TypeError, ValueError):
            return 0
    return 0


def evaluate_with_ollama(
    message_text: str, max_retries: int = 2
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    import urllib.request

    url = "http://localhost:11434/api/chat"
    model_name = getattr(config, "OLLAMA_MODEL", "llama3.1")
    prompt = build_evaluation_prompt(message_text, include_schema=True)

    data = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }

    req = urllib.request.Request(
        url,
        json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )

    last_error = ""
    for _ in range(max_retries):
        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        try:
            with urllib.request.urlopen(req, timeout=40) as response:
                result = json.loads(response.read().decode("utf-8", errors="replace"))
                if isinstance(result, dict):
                    prompt_tokens = _safe_int(result.get("prompt_eval_count"))
                    completion_tokens = _safe_int(result.get("eval_count"))
                raw_content = ((result.get("message") or {}).get("content")) if isinstance(result, dict) else ""
                content = _strip_json_fences(raw_content)
                if not content:
                    raise ValueError("Empty response content from Ollama")
                extracted = OpportunityExtraction.model_validate_json(content)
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
        except Exception as e:
            last_error = str(e)
            telemetry.record_llm_call(
                provider="ollama",
                model=model_name,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                ok=False,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                error=last_error,
            )
            if "10061" in last_error or "refused" in last_error:
                return None, "Ollama connection refused. Is Ollama running?"
            time.sleep(2)

    return None, f"Ollama failed: {last_error}"


def evaluate_with_groq(
    message_text: str,
    api_key: str,
    max_retries: int = 2,
    model_name: str | None = None,
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    try:
        client = Groq(api_key=api_key)
    except Exception as e:
        return None, f"Groq client init failed: {e}"

    prompt = build_evaluation_prompt(message_text, include_schema=True)
    resolved_model = (model_name or "").strip() or _resolve_default_groq_model()

    last_error = ""
    for _ in range(max_retries):
        t0 = time.perf_counter()
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        try:
            completion = client.chat.completions.create(
                model=resolved_model,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
            )
            usage = getattr(completion, "usage", None)
            prompt_tokens = _safe_int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = _safe_int(getattr(usage, "completion_tokens", 0) or 0)
            total_tokens = _safe_int(getattr(usage, "total_tokens", 0) or 0) or (
                prompt_tokens + completion_tokens
            )
            raw_content = completion.choices[0].message.content if completion.choices else None
            content = _strip_json_fences(raw_content)
            if not content:
                raise ValueError("Empty response content from Groq")

            extracted = OpportunityExtraction.model_validate_json(content)
            telemetry.record_llm_call(
                provider="groq",
                model=resolved_model,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                ok=True,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )
            return extracted, None
        except Exception as e:
            last_error = str(e)
            telemetry.record_llm_call(
                provider="groq",
                model=resolved_model,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                ok=False,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                error=last_error,
            )
            if _is_rate_limit_error(last_error) or _is_auth_or_model_error(last_error):
                return None, last_error
            time.sleep(2)

    return None, last_error


def evaluate_with_gemini(
    message_text: str,
    api_key: str,
    max_retries: int = 2,
    candidate_models: list[str] | None = None,
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    import warnings

    warnings.filterwarnings("ignore", message=".*automatic function calling.*")

    try:
        client = genai.Client(api_key=api_key)
    except Exception as e:
        return None, f"Gemini client init failed: {e}"

    prompt = build_evaluation_prompt(message_text, include_schema=False)

    models_to_try = list(
        candidate_models
        if candidate_models is not None
        else getattr(
            config,
            "GEMINI_MODELS",
            [
                "gemini-2.5-flash",
                "gemini-2.0-flash",
                "gemini-3-flash-preview",
            ],
        )
    )
    last_error = ""

    for model_name in models_to_try:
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
                        "response_schema": OpportunityExtraction,
                    },
                )
                usage_meta = getattr(response, "usage_metadata", None)
                prompt_tokens = _safe_int(getattr(usage_meta, "prompt_token_count", 0) or 0)
                completion_tokens = _safe_int(getattr(usage_meta, "candidates_token_count", 0) or 0)
                total_tokens = _safe_int(getattr(usage_meta, "total_token_count", 0) or 0) or (
                    prompt_tokens + completion_tokens
                )
                raw_text = _strip_json_fences(getattr(response, "text", None))
                if not raw_text:
                    raise ValueError(f"Empty response text from Gemini model {model_name}")
                extracted = OpportunityExtraction.model_validate_json(raw_text)
                telemetry.record_llm_call(
                    provider="gemini",
                    model=model_name,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )
                return extracted, None
            except Exception as e:
                last_error = str(e)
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
                low = last_error.lower()
                if "401" in low or "403" in low or "api_key_invalid" in low or "api key not valid" in low:
                    return None, last_error
                if _is_rate_limit_error(last_error):
                    if attempt < max_retries - 1:
                        print(f"    [Gemini {model_name}] Busy / Rate limit. Waiting 5s before retry...")
                        time.sleep(5)
                        continue
                    break
                if "404" in low or "not found" in low or "not supported" in low:
                    break
                if attempt < max_retries - 1:
                    time.sleep(2)
                    continue
                break

    return None, last_error
