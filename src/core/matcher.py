from __future__ import annotations

import json
import os
import re
import time
from typing import List, Optional, Tuple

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


def clean_scholarship_text(text: str, max_chars: int = 10000) -> str:
    if not text:
        return ""

    cleaned = text
    garbage_patterns = [
        r"Share this:.*?(?:\n|$)",
        r"Share on (Facebook|Twitter|WhatsApp|LinkedIn|Pinterest).*?(?:\n|$)",
        r"Leave a Reply[\s\S]*?(?=\[Official & External Links\]:|$)",
        r"Your email address will not be published\.",
        r"Cookie Policy.*?Privacy Policy",
        r"We use cookies to ensure you get the best experience.*?(?:Accept|Got it|Decline)",
        r"Follow us on (Facebook|Twitter|Instagram|Telegram|YouTube).*?(?:\n|$)",
        r"Related Posts[\s\S]*?(?=\[Official & External Links\]:|$)",
    ]
    for pattern in garbage_patterns:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    marker = "[Official & External Links]:"
    if len(cleaned) > max_chars:
        if marker in cleaned:
            idx = cleaned.rfind(marker)
            body_part = cleaned[:idx].rstrip()
            links_part = cleaned[idx:].strip()
            reserve = len(links_part) + 40
            if reserve < max_chars:
                budget = max_chars - reserve
                cleaned = (
                    body_part[:budget].rstrip()
                    + "\n... [End of scholarship details]\n\n"
                    + links_part
                )
            else:
                cleaned = cleaned[:max_chars] + "\n... [End of scholarship details]"
        else:
            cleaned = cleaned[:max_chars] + "\n... [End of scholarship details]"

    return cleaned


def build_evaluation_prompt(message_text: str, include_schema: bool = True) -> str:
    schema_section = ""
    if include_schema:
        schema_json = json.dumps(OpportunityExtraction.model_json_schema(), indent=2)
        schema_section = f"\nOutput MUST be valid JSON exactly matching this schema:\n{schema_json}\n"

    return f"""
You are an expert AI scholarship and opportunity matcher.
Analyze the scholarship or academic opportunity below, extract its metadata, and evaluate it against the Applicant Profile.

Applicant Profile:
{config.APPLICANT_PROFILE}

Scoring Rules for match_score (0-100):
* +40 pts: Field matches Theoretical, HEP, Astro, Plasma, or Computational Physics.
* +30 pts: 100% Fully Funded (Stipend + Tuition + Airfare).
* +15 pts: GPA requirement is <= 3.1 or not strictly screened.
* +15 pts: Open to Egyptian / non-EU nationals.
* Direct-Entry PhDs: US, Canadian, and Japanese (e.g., OIST) direct-entry PhDs open to B.Sc. graduates ARE eligible (do NOT set score to 0 unless a completed Master's degree is strictly required).
* Disqualifiers (Score set to 0): Strictly self-funded, ineligible nationality, requires a completed Master's degree when applicant only holds a B.Sc. (except direct-entry B.Sc.-to-PhD programs), or unrelated field (e.g., accounting, civil engineering, medicine, nursing).

Extraction Rules:
* deadline MUST be formatted as YYYY-MM-DD if a specific date is stated or inferable, "Rolling" if rolling/ongoing/open all year, "Closed" if closed/expired, or "Unspecified" otherwise.
* application_link MUST prefer the official university/program portal URL over aggregator blog URLs when both appear (inspect [Official & External Links] if present).
{schema_section}
Message to Analyze:
{message_text}
""".strip()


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
    message_text: str, api_key: str, max_retries: int = 2
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    try:
        client = Groq(api_key=api_key)
    except Exception as e:
        return None, f"Groq client init failed: {e}"

    prompt = build_evaluation_prompt(message_text, include_schema=True)
    model_name = getattr(config, "GROQ_MODEL", "openai/gpt-oss-120b")

    last_error = ""
    for _ in range(max_retries):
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
                provider="groq",
                model=model_name,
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
    message_text: str, api_key: str, max_retries: int = 2
) -> Tuple[Optional[OpportunityExtraction], Optional[str]]:
    import warnings

    warnings.filterwarnings("ignore", message=".*automatic function calling.*")

    try:
        client = genai.Client(api_key=api_key)
    except Exception as e:
        return None, f"Gemini client init failed: {e}"

    prompt = build_evaluation_prompt(message_text, include_schema=False)

    candidate_models = list(
        getattr(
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

    for model_name in candidate_models:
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
