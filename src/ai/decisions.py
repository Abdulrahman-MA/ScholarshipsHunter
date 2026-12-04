"""System-1 decision tier: typed triage questions, HTTP clients, calibrated classifier, and DecisionGate."""

from __future__ import annotations

import inspect
import json
import math
import os
import re
import socket
import time
from typing import Any, Callable, Literal
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field

from src import telemetry
from src.ai.prompts import build_decision_prompt, clean_scholarship_text
from src.ai.registry import (
    DecisionModelSpec,
    ModelsConfig,
    ThresholdConfig,
    get_stage_policy,
    load_model_registry,
    select_decision_backends,
)

TYPED_QUESTIONS: dict[str, dict[str, Any]] = {
    "is_opportunity": {
        "type": "bool",
        "prompt": (
            "Is this a concrete academic scholarship, fellowship, MSc/PhD admission, "
            "research internship, or summer/winter school?"
        ),
    },
    "field_fit": {
        "type": "choice",
        "choices": ["strong", "adjacent", "unrelated"],
        "prompt": (
            "Field alignment: strong (Theoretical/HEP/Astro/Plasma/Computational/Quantum Physics), "
            "adjacent (Math/CS/Data Science/STEM/All-fields), or unrelated (non-STEM)."
        ),
    },
    "fully_funded": {
        "type": "bool",
        "prompt": (
            "Is it 100% fully funded (tuition waiver + living stipend/salary) or "
            "zero/low tuition with living support?"
        ),
    },
    "egypt_eligible": {
        "type": "bool",
        "prompt": "Is an Egyptian / non-EU international applicant eligible?",
    },
    "gpa_clear": {
        "type": "bool",
        "prompt": (
            "Does an applicant with a B.Sc. in Physics and GPA 3.114/4.0 satisfy the "
            "degree and GPA requirements?"
        ),
    },
    "priority": {
        "type": "int",
        "min": 1,
        "max": 5,
        "prompt": "Triage priority score from 1 (lowest) to 5 (highest).",
    },
}

_FIELD_CHOICES: tuple[Literal["strong", "adjacent", "unrelated"], ...] = (
    "strong",
    "adjacent",
    "unrelated",
)


class DecisionResult(BaseModel):
    """Calibrated System-1 triage result for an opportunity candidate."""

    backend: str
    model: str
    route: Literal["reject", "accept", "escalate"]
    is_opportunity_prob: float = Field(ge=0.0, le=1.0)
    field_fit: Literal["strong", "adjacent", "unrelated"]
    field_fit_probs: dict[str, float]
    fully_funded_prob: float = Field(ge=0.0, le=1.0)
    egypt_eligible_prob: float = Field(ge=0.0, le=1.0)
    gpa_clear_prob: float = Field(ge=0.0, le=1.0)
    priority_score: int = Field(ge=1, le=5)
    qualified_prob: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0
    second_opinion_used: bool = False

    def to_hint_dict(self) -> dict[str, Any]:
        """Compact summary dictionary suitable for downstream prompt hints."""
        return {
            "route": self.route,
            "qualified_prob": self.qualified_prob,
            "field_fit": self.field_fit,
            "priority_score": self.priority_score,
            "reasons": list(self.reasons),
        }


def _clamp_prob(value: float, eps: float = 1e-4) -> float:
    return max(eps, min(1.0 - eps, float(value)))


def _temperature_scale_prob(prob: float, temperature: float) -> float:
    """Apply logit temperature scaling to calibrate confidence."""
    p = _clamp_prob(prob)
    temp = float(temperature)
    if temp <= 0.0 or abs(temp - 1.0) < 1e-9:
        return round(p, 4)
    logit = math.log(p / (1.0 - p))
    scaled = 1.0 / (1.0 + math.exp(-logit / temp))
    return round(_clamp_prob(scaled, eps=1e-6), 4)


def _temperature_scale_categorical(
    probs: dict[str, float],
    temperature: float,
) -> dict[str, float]:
    """Apply temperature scaling to a categorical distribution over field_fit."""
    raw = {k: max(1e-4, float(probs.get(k, 0.0))) for k in _FIELD_CHOICES}
    total = sum(raw.values()) or 1.0
    normed = {k: v / total for k, v in raw.items()}
    temp = float(temperature)
    if temp <= 0.0 or abs(temp - 1.0) < 1e-9:
        return {k: round(v, 4) for k, v in normed.items()}
    inv_t = 1.0 / temp
    powered = {k: v**inv_t for k, v in normed.items()}
    denom = sum(powered.values()) or 1.0
    return {k: round(v / denom, 4) for k, v in powered.items()}


def _compute_qualified_prob(
    *,
    is_opportunity_prob: float,
    field_fit_probs: dict[str, float],
    fully_funded_prob: float,
    egypt_eligible_prob: float,
    gpa_clear_prob: float,
) -> float:
    """Combine calibrated typed-question probabilities into a single qualification probability."""
    p_fit = max(
        0.01,
        min(
            0.99,
            float(field_fit_probs.get("strong", 0.0))
            + 0.72 * float(field_fit_probs.get("adjacent", 0.0)),
        ),
    )
    gates = [
        max(1e-4, float(is_opportunity_prob)),
        max(1e-4, p_fit),
        max(1e-4, float(fully_funded_prob)),
        max(1e-4, float(egypt_eligible_prob)),
        max(1e-4, float(gpa_clear_prob)),
    ]
    g_min = min(gates)
    g_geom = math.prod(gates) ** (1.0 / len(gates))
    combined = (g_min**0.75) * (g_geom**0.25)
    return round(max(0.0, min(1.0, combined)), 4)


def _route_from_prob(
    qualified_prob: float,
    thresholds: ThresholdConfig,
) -> Literal["reject", "accept", "escalate"]:
    if qualified_prob < thresholds.reject_max_prob:
        return "reject"
    if qualified_prob >= thresholds.accept_min_prob:
        return "accept"
    return "escalate"


def _resolve_api_key(api_key_env: str) -> str:
    if not api_key_env:
        return ""
    val = os.getenv(api_key_env, "").strip()
    if val:
        return val
    plural = os.getenv(f"{api_key_env}S", "").strip()
    if plural:
        return plural.split(",")[0].strip()
    return ""


def _call_post_fn(
    post_fn: Callable[..., Any],
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float,
) -> Any:
    """Invoke a caller-supplied post_fn flexibly across common test mock signatures."""
    sig = inspect.signature(post_fn)
    params = list(sig.parameters.values())
    has_kwargs = any(p.kind == p.VAR_KEYWORD for p in params)
    has_varargs = any(p.kind == p.VAR_POSITIONAL for p in params)
    pos_params = [
        p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]

    if has_varargs or len(pos_params) >= 4:
        return post_fn(url, payload, headers, timeout_s)
    if len(pos_params) == 3:
        return post_fn(url, payload, headers)
    if len(pos_params) == 2:
        if has_kwargs:
            return post_fn(url, payload, headers=headers, timeout=timeout_s)
        return post_fn(url, payload)
    if len(pos_params) == 1:
        return post_fn(payload)
    return post_fn()


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float,
    post_fn: Callable[..., Any] | None = None,
) -> Any:
    """Send JSON POST request via post_fn or stdlib urllib."""
    if post_fn is not None:
        return _call_post_fn(post_fn, url, payload, headers, timeout_s)

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid HTTP URL scheme: {parsed.scheme!r}")

    body = json.dumps(payload).encode("utf-8")
    req = Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=float(timeout_s)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"HTTP request to {url} failed: {exc}") from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _extract_json_dict(raw: Any) -> dict[str, Any]:
    """Extract a structured dictionary from diverse HTTP JSON/text payloads."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")

    if isinstance(raw, str):
        text = raw.strip()
        fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
        if fenced:
            text = fenced.group(1).strip()
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            brace_match = re.search(r"\{[\s\S]*\}", text)
            if not brace_match:
                raise RuntimeError("Response did not contain valid JSON object")
            try:
                decoded = json.loads(brace_match.group(0))
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Malformed JSON in response: {exc}") from exc
        if not isinstance(decoded, dict):
            raise RuntimeError("Parsed JSON payload is not an object")
        return _extract_json_dict(decoded)

    if not isinstance(raw, dict):
        raise RuntimeError(f"Unsupported response payload type: {type(raw).__name__}")

    for wrapper_key in ("answers", "result", "probs", "prediction", "data"):
        inner = raw.get(wrapper_key)
        if isinstance(inner, dict):
            return inner

    msg = raw.get("message")
    if isinstance(msg, dict) and "content" in msg:
        return _extract_json_dict(msg["content"])

    if isinstance(raw.get("response"), str):
        return _extract_json_dict(raw["response"])

    choices = raw.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            c_msg = first.get("message")
            if isinstance(c_msg, dict) and "content" in c_msg:
                return _extract_json_dict(c_msg["content"])
            if isinstance(first.get("text"), str):
                return _extract_json_dict(first["text"])

    return raw


def _coerce_prob(value: Any, default: float = 0.5) -> float:
    if isinstance(value, bool):
        return 0.92 if value else 0.08
    if isinstance(value, (int, float)):
        v = float(value)
        if 1.0 < v <= 100.0:
            v = v / 100.0
        return max(0.0, min(1.0, v))
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "1"):
            return 0.92
        if low in ("false", "no", "0"):
            return 0.08
        try:
            return _coerce_prob(float(low), default=default)
        except ValueError:
            return default
    return default


def _build_decision_from_payload(
    *,
    payload: dict[str, Any],
    backend: str,
    model: str,
    thresholds: ThresholdConfig,
    latency_ms: float,
) -> DecisionResult:
    """Normalize raw model output, apply temperature scaling, and route."""
    temp = thresholds.temperature

    raw_is_opp = _coerce_prob(
        payload.get("is_opportunity_prob", payload.get("is_opportunity", 0.5))
    )
    raw_funded = _coerce_prob(
        payload.get("fully_funded_prob", payload.get("fully_funded", 0.5))
    )
    raw_egypt = _coerce_prob(
        payload.get("egypt_eligible_prob", payload.get("egypt_eligible", 0.5))
    )
    raw_gpa = _coerce_prob(
        payload.get("gpa_clear_prob", payload.get("gpa_clear", 0.5))
    )

    raw_ff_probs = payload.get("field_fit_probs")
    raw_ff_label = str(payload.get("field_fit", "")).strip().lower()
    if isinstance(raw_ff_probs, dict) and any(k in raw_ff_probs for k in _FIELD_CHOICES):
        ff_probs_in = {
            k: max(1e-4, _coerce_prob(raw_ff_probs.get(k, 0.0), default=0.05))
            for k in _FIELD_CHOICES
        }
    else:
        presets: dict[str, dict[str, float]] = {
            "strong": {"strong": 0.88, "adjacent": 0.09, "unrelated": 0.03},
            "adjacent": {"strong": 0.14, "adjacent": 0.76, "unrelated": 0.10},
            "unrelated": {"strong": 0.02, "adjacent": 0.06, "unrelated": 0.92},
        }
        ff_probs_in = presets.get(
            raw_ff_label,
            {"strong": 0.20, "adjacent": 0.55, "unrelated": 0.25},
        )

    scaled_ff_probs = _temperature_scale_categorical(ff_probs_in, temp)
    field_fit: Literal["strong", "adjacent", "unrelated"]
    if raw_ff_label in _FIELD_CHOICES and not isinstance(raw_ff_probs, dict):
        field_fit = raw_ff_label  # type: ignore[assignment]
    else:
        field_fit = max(_FIELD_CHOICES, key=lambda k: scaled_ff_probs[k])

    is_opp_prob = _temperature_scale_prob(raw_is_opp, temp)
    funded_prob = _temperature_scale_prob(raw_funded, temp)
    egypt_prob = _temperature_scale_prob(raw_egypt, temp)
    gpa_prob = _temperature_scale_prob(raw_gpa, temp)

    raw_prio = payload.get("priority_score", payload.get("priority", 3))
    try:
        priority_score = max(1, min(5, int(round(float(raw_prio)))))
    except (TypeError, ValueError):
        priority_score = 3

    raw_reasons = payload.get("reasons", [])
    if isinstance(raw_reasons, list):
        reasons = [str(r).strip() for r in raw_reasons if str(r).strip()]
    elif isinstance(raw_reasons, str) and raw_reasons.strip():
        reasons = [raw_reasons.strip()]
    else:
        reasons = []

    qualified_prob = _compute_qualified_prob(
        is_opportunity_prob=is_opp_prob,
        field_fit_probs=scaled_ff_probs,
        fully_funded_prob=funded_prob,
        egypt_eligible_prob=egypt_prob,
        gpa_clear_prob=gpa_prob,
    )
    route = _route_from_prob(qualified_prob, thresholds)

    return DecisionResult(
        backend=backend,
        model=model,
        route=route,
        is_opportunity_prob=is_opp_prob,
        field_fit=field_fit,
        field_fit_probs=scaled_ff_probs,
        fully_funded_prob=funded_prob,
        egypt_eligible_prob=egypt_prob,
        gpa_clear_prob=gpa_prob,
        priority_score=priority_score,
        qualified_prob=qualified_prob,
        reasons=reasons,
        latency_ms=round(max(0.0, latency_ms), 3),
        second_opinion_used=False,
    )


class SystemOneHTTPClient:
    """HTTP client for OpenAI/TypeSafe `/v1/systemone` typed-question endpoints."""

    def __init__(
        self,
        spec: DecisionModelSpec,
        thresholds: ThresholdConfig | None = None,
        post_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.spec = spec
        self.thresholds = thresholds or ThresholdConfig()
        self.post_fn = post_fn

    def decide(self, text: str) -> DecisionResult:
        endpoint = self.spec.resolved_endpoint()
        if not endpoint and self.post_fn is None:
            raise RuntimeError(f"Endpoint not configured for {self.spec.name}")

        api_key = _resolve_api_key(self.spec.api_key_env)
        if self.spec.api_key_env and not api_key and self.post_fn is None:
            raise RuntimeError(
                f"Missing API key environment variable {self.spec.api_key_env} for {self.spec.name}"
            )

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": self.spec.model,
            "text": clean_scholarship_text(text, max_chars=4000),
            "questions": TYPED_QUESTIONS,
        }

        t0 = time.perf_counter()
        raw_resp = _http_post_json(
            endpoint or self.spec.default_endpoint,
            payload,
            headers,
            timeout_s=self.spec.timeout_s,
            post_fn=self.post_fn,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        parsed = _extract_json_dict(raw_resp)
        return _build_decision_from_payload(
            payload=parsed,
            backend=self.spec.backend,
            model=self.spec.model,
            thresholds=self.thresholds,
            latency_ms=latency_ms,
        )


class LayaHTTPClient:
    """HTTP client for local Laya/Ollama `/api/chat` or `/predict` endpoints."""

    def __init__(
        self,
        spec: DecisionModelSpec,
        thresholds: ThresholdConfig | None = None,
        post_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.spec = spec
        self.thresholds = thresholds or ThresholdConfig()
        self.post_fn = post_fn

    def decide(self, text: str) -> DecisionResult:
        endpoint = self.spec.resolved_endpoint()
        if not endpoint and self.post_fn is None:
            raise RuntimeError(f"Endpoint not configured for {self.spec.name}")

        target_url = endpoint or self.spec.default_endpoint
        prompt = build_decision_prompt(text)
        cleaned = clean_scholarship_text(text, max_chars=4000)

        if target_url.rstrip("/").endswith(("/predict", "/classify")):
            payload: dict[str, Any] = {
                "model": self.spec.model,
                "text": cleaned,
                "prompt": prompt,
            }
        else:
            payload = {
                "model": self.spec.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "format": "json",
            }

        headers = {"Content-Type": "application/json"}
        api_key = _resolve_api_key(self.spec.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        t0 = time.perf_counter()
        raw_resp = _http_post_json(
            target_url,
            payload,
            headers,
            timeout_s=self.spec.timeout_s,
            post_fn=self.post_fn,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        parsed = _extract_json_dict(raw_resp)
        return _build_decision_from_payload(
            payload=parsed,
            backend=self.spec.backend,
            model=self.spec.model,
            thresholds=self.thresholds,
            latency_ms=latency_ms,
        )


# ---------------------------------------------------------------------------
# Calibrated local heuristic decision classifier (zero-network, <1 ms)
# ---------------------------------------------------------------------------

_RE_OPPORTUNITY = re.compile(
    r"\b(?:scholarships?|fellowships?|master(?:'s|s)?|m\.?\s?sc\.?|ph\.?\s?d\.?|doctoral|"
    r"doctorate|internships?|summer\s+school|winter\s+school|research\s+position|"
    r"research\s+assistant(?:ship)?|postgraduate|diploma|grants?|stipend|tuition|"
    r"fully\s+funded|admission|apply\s+now|application\s+deadline|erasmus|daad|"
    r"fulbright|chevening|mext|marie\s+curie|cern|ictp|oist|desy|helmholtz)\b",
    re.IGNORECASE,
)

_RE_NOISE_OR_ERROR = re.compile(
    r"\b(?:404\s+not\s+found|page\s+not\s+found|access\s+denied|enable\s+javascript|"
    r"checking\s+your\s+browser|buy\s+now|casino|forex|crypto\s+airdrop|"
    r"click\s+here\s+to\s+win|loan\s+offer)\b",
    re.IGNORECASE,
)

_RE_ADVICE_ONLY = re.compile(
    r"\b(?:how\s+to\s+write\s+a\s+(?:motivation\s+letter|sop|statement\s+of\s+purpose|cv)|"
    r"tips\s+for\s+winning\s+scholarships?|essay\s+writing\s+guide|"
    r"ielts\s+preparation\s+tips|cv\s+template|sop\s+samples?)\b",
    re.IGNORECASE,
)

_RE_CONCRETE_OFFER = re.compile(
    r"\b(?:deadline|stipend|tuition|apply|eligible|eligibility|award\s+amount|"
    r"monthly\s+allowance|living\s+allowance|fellowship|internship|university|institute)\b",
    re.IGNORECASE,
)

_RE_PHYSICS_STRONG = re.compile(
    r"\b(?:theoretical\s+physics|high[- ]energy\s+physics|\bhep\b|particle\s+physics|"
    r"astrophysics|cosmology|general\s+relativity|plasma\s+physics|"
    r"computational\s+physics|quantum\s+(?:physics|mechanics|field\s+theory|"
    r"information|computing|optics)|condensed\s+matter|nuclear\s+physics|"
    r"mathematical\s+physics|statistical\s+physics|physical\s+sciences?|physics|"
    r"cern|desy|ictp|oist|perimeter\s+institute|max\s+planck\s+institute\s+for\s+physics)\b",
    re.IGNORECASE,
)

_RE_STEM_ADJACENT = re.compile(
    r"\b(?:applied\s+math(?:ematics)?|mathematics|statistics|computer\s+science|"
    r"scientific\s+computing|computational\s+science|data\s+science|machine\s+learning|"
    r"artificial\s+intelligence|quantum|astronomy|space\s+science|"
    r"atmospheric\s+science|meteorology|climate\s+modeling|materials\s+science|"
    r"engineering\s+physics|natural\s+sciences?|\bstem\b|chemistry|aerospace|robotics|"
    r"optics|photonics)\b",
    re.IGNORECASE,
)

_RE_ALL_FIELDS = re.compile(
    r"\b(?:all\s+(?:academic\s+)?(?:fields|subjects|disciplines|majors|programs|areas)|"
    r"any\s+(?:field|subject|discipline|major)|open\s+to\s+all\s+(?:fields|majors|disciplines)|"
    r"various\s+disciplines|wide\s+range\s+of\s+(?:fields|disciplines))\b",
    re.IGNORECASE,
)

_RE_UNRELATED_DOMAIN = re.compile(
    r"\b(?:accounting|nursing|midwifery|\bmbbs\b|medicine|medical\s+school|dentistry|"
    r"pharmacy|pharmacology|law\s+school|\bllb\b|\bllm\b|marketing|\bmba\b|"
    r"business\s+administration|corporate\s+finance|banking|hospitality|tourism|"
    r"culinary|social\s+work|journalism|fine\s+arts|graphic\s+design|fashion\s+design|"
    r"civil\s+engineering|architecture|veterinary|theology|public\s+health)\b",
    re.IGNORECASE,
)

_RE_FUNDED_STRONG = re.compile(
    r"\b(?:fully\s+funded|100%\s+funded|full\s+scholarship|full\s+tuition|"
    r"tuition\s+waiver|tuition[- ]free|no\s+tuition(?:\s+fees?)?|"
    r"(?:monthly|annual|living)\s+stipend|\bstipend\b|living\s+allowance|"
    r"airfare|travel\s+(?:allowance|grant)|paid\s+internship|salaried|"
    r"assistantship|covers\s+tuition\s+and\s+living|dsu\s+scholarship|"
    r"erasmus\s+mundus|daad|mext|chevening|fulbright|oist|ictp|cern)\b",
    re.IGNORECASE,
)

_RE_FUNDED_MODERATE = re.compile(
    r"\b(?:funded|financial\s+support|financial\s+aid|living\s+expenses|"
    r"accommodation\s+provided|salary|remuneration|fellowship\s+grant)\b",
    re.IGNORECASE,
)

_RE_SELF_FUNDED = re.compile(
    r"\b(?:self[- ]funded|tuition[- ]only(?:\s+waiver)?|no\s+stipend|"
    r"without\s+stipend|no\s+living\s+allowance|unpaid|volunteer\s+position|"
    r"no\s+financial\s+support|no\s+funding\s+available|students?\s+must\s+pay\s+their\s+own)\b",
    re.IGNORECASE,
)

_RE_EGYPT_POSITIVE = re.compile(
    r"\b(?:egypt|egyptian|international\s+students?|all\s+nationalities|"
    r"any\s+nationality|developing\s+countries|global\s+south|\bmena\b|"
    r"middle\s+east|african\s+students?|worldwide|open\s+to\s+all\s+countries|"
    r"non[- ]eu|non[- ]eea)\b",
    re.IGNORECASE,
)

_RE_CITIZENSHIP_EXCLUSIVE = re.compile(
    r"\b(?:"
    r"(?:u\.?\s?s\.?|american|eu|european\s+union|eea|uk|british|australian|canadian|"
    r"domestic|local)\s+(?:citizens?|nationals?|students?|residents?)\s+only|"
    r"only\s+(?:open\s+to|for|available\s+to)\s+(?:u\.?\s?s\.?|american|eu|european\s+union|"
    r"eea|uk|british|australian|canadian|domestic|local)\s+(?:citizens?|nationals?|students?)|"
    r"restricted\s+to\s+(?:u\.?\s?s\.?|american|eu|european\s+union|eea|uk|british|"
    r"australian|canadian|domestic)\s+(?:citizens?|nationals?|students?)|"
    r"must\s+be\s+(?:a\s+)?(?:u\.?\s?s\.?|american|uk|british|australian|canadian|eu)\s+"
    r"(?:citizen|national)"
    r")\b",
    re.IGNORECASE,
)

_RE_MASTERS_REQUIRED = re.compile(
    r"\b(?:completed\s+master(?:'s|s)?\s+degree\s+(?:is\s+)?required|"
    r"must\s+(?:already\s+)?hold\s+(?:a\s+)?(?:completed\s+)?master(?:'s|s)?(?:\s+degree)?|"
    r"requires\s+(?:a\s+)?completed\s+master(?:'s|s)?|"
    r"master(?:'s|s)?\s+degree\s+is\s+(?:strictly\s+)?required|"
    r"applicants?\s+must\s+(?:have|possess)\s+(?:a\s+)?master(?:'s|s)?\s+degree)\b",
    re.IGNORECASE,
)

_RE_BSC_OR_DIRECT_ELIGIBLE = re.compile(
    r"\b(?:bachelor(?:'s|s)?|b\.?\s?sc\.?|bsc|undergraduate|direct[- ]entry|"
    r"integrated\s+ph\.?\s?d\.?|master(?:'s|s)?\s+track|b\.?\s?sc\.?[- ]to[- ]ph\.?\s?d\.?|"
    r"m\.?\s?sc\.?\s+program|master(?:'s|s)?\s+(?:program|programme|degree\s+in))\b",
    re.IGNORECASE,
)

_RE_HIGH_GPA = re.compile(
    r"(?:minimum\s+gpa|gpa\s+(?:of\s+at\s+least|>=|above|requirement\s+of))\s*[:\-]?\s*([34]\.\d+)",
    re.IGNORECASE,
)

_RE_GOOD_GPA = re.compile(
    r"(?:minimum\s+gpa|gpa\s+(?:of\s+at\s+least|>=|above)?)\s*[:\-]?\s*([23]\.[01])",
    re.IGNORECASE,
)


class CalibratedLocalDecisionClient:
    """Deterministic, zero-network calibrated System-1 heuristic classifier."""

    def __init__(
        self,
        spec: DecisionModelSpec | None = None,
        thresholds: ThresholdConfig | None = None,
    ) -> None:
        self.spec = spec or DecisionModelSpec(
            name="calibrated_heuristic",
            backend="local_calibrated",
            model="heuristic-v1",
        )
        self.thresholds = thresholds or ThresholdConfig()

    def decide(self, text: str) -> DecisionResult:
        t0 = time.perf_counter()
        cleaned = clean_scholarship_text(text, max_chars=8000)
        reasons: list[str] = []

        # 1. is_opportunity_prob
        opp_hits = _RE_OPPORTUNITY.findall(cleaned)
        noise_hit = bool(_RE_NOISE_OR_ERROR.search(cleaned))
        advice_hit = bool(_RE_ADVICE_ONLY.search(cleaned))
        concrete_hits = _RE_CONCRETE_OFFER.findall(cleaned)
        word_count = len(cleaned.split())

        if not cleaned or word_count < 4:
            raw_is_opp = 0.05
            reasons.append("empty or trivially short input")
        elif noise_hit and len(opp_hits) == 0:
            raw_is_opp = 0.06
            reasons.append("noise/error page without opportunity signals")
        elif advice_hit and len(concrete_hits) <= 1 and len(opp_hits) <= 2:
            raw_is_opp = 0.14
            reasons.append("advice/guide article without concrete opportunity offer")
        elif len(opp_hits) >= 2:
            raw_is_opp = min(0.96, 0.78 + 0.04 * min(len(opp_hits), 5))
        elif len(opp_hits) == 1:
            raw_is_opp = 0.78
        else:
            raw_is_opp = 0.20 if word_count < 15 else 0.42
            reasons.append("weak academic opportunity signal")

        # 2. field_fit
        physics_hits = _RE_PHYSICS_STRONG.findall(cleaned)
        stem_hits = _RE_STEM_ADJACENT.findall(cleaned)
        all_fields_hit = bool(_RE_ALL_FIELDS.search(cleaned))
        unrelated_hits = _RE_UNRELATED_DOMAIN.findall(cleaned)

        if physics_hits:
            ff_probs_raw = {"strong": 0.90, "adjacent": 0.08, "unrelated": 0.02}
            reasons.append(f"physics alignment ({physics_hits[0]})")
        elif stem_hits:
            ff_probs_raw = {"strong": 0.16, "adjacent": 0.78, "unrelated": 0.06}
            reasons.append(f"adjacent STEM alignment ({stem_hits[0]})")
        elif all_fields_hit:
            ff_probs_raw = {"strong": 0.20, "adjacent": 0.65, "unrelated": 0.15}
            reasons.append("general all-fields listing (kept in uncertainty/eligible band)")
        elif unrelated_hits:
            ff_probs_raw = {"strong": 0.02, "adjacent": 0.06, "unrelated": 0.92}
            reasons.append(f"unrelated non-STEM domain ({unrelated_hits[0]})")
        else:
            ff_probs_raw = {"strong": 0.18, "adjacent": 0.56, "unrelated": 0.26}
            reasons.append("field not explicitly specified (ambiguous)")

        # 3. fully_funded_prob
        self_funded_hit = bool(_RE_SELF_FUNDED.search(cleaned))
        funding_positive_text = (
            _RE_SELF_FUNDED.sub(" ", cleaned) if self_funded_hit else cleaned
        )
        funded_strong = _RE_FUNDED_STRONG.findall(funding_positive_text)
        funded_mod = _RE_FUNDED_MODERATE.findall(funding_positive_text)

        if self_funded_hit and not funded_strong:
            raw_funded = 0.07
            reasons.append("explicit self-funded / unpaid / no-stipend disqualifier")
        elif funded_strong:
            raw_funded = min(0.96, 0.84 + 0.03 * min(len(funded_strong), 4))
            if self_funded_hit:
                raw_funded = 0.52
                reasons.append("mixed funding signals (self-funded and funded terms present)")
        elif funded_mod:
            raw_funded = 0.68
        else:
            raw_funded = 0.54
            reasons.append("funding details not explicitly stated")

        # 4. egypt_eligible_prob
        egypt_pos = _RE_EGYPT_POSITIVE.findall(cleaned)
        exclusive_citizenship = bool(_RE_CITIZENSHIP_EXCLUSIVE.search(cleaned))

        if exclusive_citizenship and not egypt_pos:
            raw_egypt = 0.06
            reasons.append("exclusive non-Egyptian citizenship restriction")
        elif egypt_pos:
            raw_egypt = 0.92
        else:
            raw_egypt = 0.68

        # 5. gpa_clear_prob & degree check
        masters_req = bool(_RE_MASTERS_REQUIRED.search(cleaned))
        bsc_or_direct = bool(_RE_BSC_OR_DIRECT_ELIGIBLE.search(cleaned))
        high_gpa_match = _RE_HIGH_GPA.search(cleaned)
        good_gpa_match = _RE_GOOD_GPA.search(cleaned)

        high_gpa_fail = False
        if high_gpa_match:
            try:
                cutoff = float(high_gpa_match.group(1))
                if cutoff > 3.20:
                    high_gpa_fail = True
                    reasons.append(f"GPA cutoff {cutoff:.2f} exceeds applicant 3.114")
            except ValueError:
                pass

        if high_gpa_fail:
            raw_gpa = 0.08
        elif masters_req and not bsc_or_direct:
            raw_gpa = 0.08
            reasons.append("requires completed Master's degree without B.Sc./direct-entry track")
        elif good_gpa_match or bsc_or_direct:
            raw_gpa = 0.90
        else:
            raw_gpa = 0.78

        # 6. Temperature calibration + aggregation
        temp = self.thresholds.temperature
        scaled_ff_probs = _temperature_scale_categorical(ff_probs_raw, temp)
        field_fit: Literal["strong", "adjacent", "unrelated"] = max(
            _FIELD_CHOICES, key=lambda k: scaled_ff_probs[k]
        )

        is_opp_prob = _temperature_scale_prob(raw_is_opp, temp)
        funded_prob = _temperature_scale_prob(raw_funded, temp)
        egypt_prob = _temperature_scale_prob(raw_egypt, temp)
        gpa_prob = _temperature_scale_prob(raw_gpa, temp)

        qualified_prob = _compute_qualified_prob(
            is_opportunity_prob=is_opp_prob,
            field_fit_probs=scaled_ff_probs,
            fully_funded_prob=funded_prob,
            egypt_eligible_prob=egypt_prob,
            gpa_clear_prob=gpa_prob,
        )
        route = _route_from_prob(qualified_prob, self.thresholds)

        if route == "reject":
            priority_score = 1
        elif field_fit == "strong" and qualified_prob >= self.thresholds.accept_min_prob:
            priority_score = 5
        elif qualified_prob >= self.thresholds.accept_min_prob:
            priority_score = 4
        elif qualified_prob >= 0.45:
            priority_score = 3
        else:
            priority_score = 2

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return DecisionResult(
            backend=self.spec.backend,
            model=self.spec.model,
            route=route,
            is_opportunity_prob=is_opp_prob,
            field_fit=field_fit,
            field_fit_probs=scaled_ff_probs,
            fully_funded_prob=funded_prob,
            egypt_eligible_prob=egypt_prob,
            gpa_clear_prob=gpa_prob,
            priority_score=priority_score,
            qualified_prob=qualified_prob,
            reasons=reasons,
            latency_ms=round(max(0.0, latency_ms), 3),
            second_opinion_used=False,
        )


_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_TCP_PROBE_CACHE: dict[tuple[str, int], tuple[float, bool]] = {}
_TCP_PROBE_CACHE_TTL_S: float = 60.0
_LOOPBACK_PROBE_TIMEOUT_S: float = 0.05
_REMOTE_PROBE_TIMEOUT_S: float = 1.5


def _default_probe_timeout(host: str) -> float:
    if host.strip().lower() in _LOOPBACK_HOSTS:
        return _LOOPBACK_PROBE_TIMEOUT_S
    return _REMOTE_PROBE_TIMEOUT_S


def _fast_tcp_reachable(
    endpoint: str,
    timeout_s: float | None = None,
    cache_ttl_s: float = _TCP_PROBE_CACHE_TTL_S,
) -> bool:
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.hostname
    if not host:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    cache_key = (host.lower(), int(port))
    now = time.monotonic()

    if cache_ttl_s > 0.0:
        cached = _TCP_PROBE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < cache_ttl_s:
            return cached[1]

    effective_timeout = (
        max(0.02, float(timeout_s))
        if timeout_s is not None
        else _default_probe_timeout(host)
    )
    try:
        with socket.create_connection((host, port), timeout=effective_timeout):
            reachable = True
    except OSError:
        reachable = False

    if cache_ttl_s > 0.0:
        _TCP_PROBE_CACHE[cache_key] = (now, reachable)
    return reachable


def _combine_second_opinion(
    primary: DecisionResult,
    secondary: DecisionResult,
    thresholds: ThresholdConfig,
) -> DecisionResult:
    """Combine primary and secondary DecisionResult predictions on uncertainty."""
    is_opp = round(0.5 * (primary.is_opportunity_prob + secondary.is_opportunity_prob), 4)
    funded = round(0.5 * (primary.fully_funded_prob + secondary.fully_funded_prob), 4)
    egypt = round(0.5 * (primary.egypt_eligible_prob + secondary.egypt_eligible_prob), 4)
    gpa = round(0.5 * (primary.gpa_clear_prob + secondary.gpa_clear_prob), 4)

    combined_ff = {
        k: 0.5 * (primary.field_fit_probs.get(k, 0.0) + secondary.field_fit_probs.get(k, 0.0))
        for k in _FIELD_CHOICES
    }
    ff_sum = sum(combined_ff.values()) or 1.0
    combined_ff = {k: round(v / ff_sum, 4) for k, v in combined_ff.items()}
    field_fit: Literal["strong", "adjacent", "unrelated"] = max(
        _FIELD_CHOICES, key=lambda k: combined_ff[k]
    )

    qualified_prob = _compute_qualified_prob(
        is_opportunity_prob=is_opp,
        field_fit_probs=combined_ff,
        fully_funded_prob=funded,
        egypt_eligible_prob=egypt,
        gpa_clear_prob=gpa,
    )
    route = _route_from_prob(qualified_prob, thresholds)
    priority_score = max(1, min(5, round(0.5 * (primary.priority_score + secondary.priority_score))))

    merged_reasons: list[str] = []
    for reason in [*primary.reasons, *secondary.reasons]:
        if reason and reason not in merged_reasons:
            merged_reasons.append(reason)

    return DecisionResult(
        backend=primary.backend,
        model=primary.model,
        route=route,
        is_opportunity_prob=is_opp,
        field_fit=field_fit,
        field_fit_probs=combined_ff,
        fully_funded_prob=funded,
        egypt_eligible_prob=egypt,
        gpa_clear_prob=gpa,
        priority_score=priority_score,
        qualified_prob=qualified_prob,
        reasons=merged_reasons,
        latency_ms=round(primary.latency_ms + secondary.latency_ms, 3),
        second_opinion_used=True,
    )


class DecisionGate:
    """Cascading System-1 triage gate with optional second-opinion corroboration."""

    def __init__(
        self,
        registry: ModelsConfig | None = None,
        client_factory: Callable[[DecisionModelSpec], Any] | None = None,
        second_opinion: bool | None = None,
        http_probe_enabled: bool = False,
    ) -> None:
        self.registry = registry if registry is not None else load_model_registry()
        self.client_factory = client_factory
        self.second_opinion = second_opinion
        self.http_probe_enabled = http_probe_enabled

    def _build_client(self, spec: DecisionModelSpec) -> Any | None:
        if self.client_factory is not None:
            return self.client_factory(spec)

        if spec.backend == "local_calibrated":
            return CalibratedLocalDecisionClient(
                spec=spec,
                thresholds=self.registry.thresholds,
            )

        if spec.api_key_env and not _resolve_api_key(spec.api_key_env):
            return None

        endpoint_override = (
            os.getenv(spec.endpoint_env, "").strip() if spec.endpoint_env else ""
        )
        if not self.http_probe_enabled and not endpoint_override:
            return None

        endpoint = spec.resolved_endpoint()
        if not endpoint or not _fast_tcp_reachable(endpoint):
            return None

        if spec.backend == "laya_http":
            return LayaHTTPClient(spec=spec, thresholds=self.registry.thresholds)
        if spec.backend == "systemone_http":
            return SystemOneHTTPClient(spec=spec, thresholds=self.registry.thresholds)
        return None

    def decide(
        self,
        text: str,
        stage: str | None = None,
        use_second_opinion: bool | None = None,
    ) -> DecisionResult:
        """Run System-1 triage across enabled backends in priority order."""
        if use_second_opinion is None:
            use_second_opinion = (
                self.second_opinion
                if self.second_opinion is not None
                else (
                    get_stage_policy(stage, self.registry).second_opinion_on_uncertainty
                    if stage
                    else False
                )
            )
        else:
            use_second_opinion = bool(use_second_opinion)

        enabled_specs = select_decision_backends(self.registry)
        primary_result: DecisionResult | None = None
        primary_spec_name = ""
        start_idx = 0

        for idx, spec in enumerate(enabled_specs):
            client = self._build_client(spec)
            if client is None:
                continue
            try:
                res = client.decide(text)
            except Exception as exc:
                telemetry.record_llm_call(
                    provider=f"system1:{spec.backend}",
                    model=spec.model,
                    duration_ms=0.0,
                    ok=False,
                    error=str(exc),
                )
                continue

            telemetry.record_llm_call(
                provider=f"system1:{res.backend}",
                model=res.model,
                duration_ms=res.latency_ms,
                ok=True,
            )
            primary_result = res
            primary_spec_name = spec.name
            start_idx = idx + 1
            break

        if primary_result is None:
            fallback = CalibratedLocalDecisionClient(thresholds=self.registry.thresholds)
            primary_result = fallback.decide(text)
            telemetry.record_llm_call(
                provider=f"system1:{primary_result.backend}",
                model=primary_result.model,
                duration_ms=primary_result.latency_ms,
                ok=True,
            )
            return primary_result

        if primary_result.route == "escalate" and use_second_opinion:
            for spec in enabled_specs[start_idx:]:
                if spec.name == primary_spec_name:
                    continue
                client = self._build_client(spec)
                if client is None:
                    continue
                try:
                    second_res = client.decide(text)
                except Exception as exc:
                    telemetry.record_llm_call(
                        provider=f"system1:{spec.backend}",
                        model=spec.model,
                        duration_ms=0.0,
                        ok=False,
                        error=str(exc),
                    )
                    continue

                telemetry.record_llm_call(
                    provider=f"system1:{second_res.backend}",
                    model=second_res.model,
                    duration_ms=second_res.latency_ms,
                    ok=True,
                )
                return _combine_second_opinion(
                    primary_result,
                    second_res,
                    self.registry.thresholds,
                )

        return primary_result
