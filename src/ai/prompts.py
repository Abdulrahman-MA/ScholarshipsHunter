"""Single shared prompt builder and text cleaner for System-1 & generative tiers."""

from __future__ import annotations

import json
import re
from typing import Any

from src.core import config

SCORING_RULES = """Scoring Rules for match_score (0-100):
* +40 pts: Field matches Theoretical, HEP, Astro, Plasma, or Computational Physics.
* +30 pts: 100% Fully Funded (Stipend + Tuition + Airfare).
* +15 pts: GPA requirement is <= 3.1 or not strictly screened.
* +15 pts: Open to Egyptian / non-EU nationals.
* Direct-Entry PhDs: US, Canadian, and Japanese (e.g., OIST) direct-entry PhDs open to B.Sc. graduates ARE eligible (do NOT set score to 0 unless a completed Master's degree is strictly required).
* Disqualifiers (Score set to 0): Strictly self-funded, ineligible nationality, requires a completed Master's degree when applicant only holds a B.Sc. (except direct-entry B.Sc.-to-PhD programs), or unrelated field (e.g., accounting, civil engineering, medicine, nursing)."""

EXTRACTION_RULES = """Extraction Rules:
* deadline MUST be formatted as YYYY-MM-DD if a specific date is stated or inferable, "Rolling" if rolling/ongoing/open all year, "Closed" if closed/expired, or "Unspecified" otherwise.
* application_link MUST prefer the official university/program portal URL over aggregator blog URLs when both appear (inspect [Official & External Links] if present)."""

_GARBAGE_PATTERNS = (
    r"Share this:.*?(?:\n|$)",
    r"Share on (Facebook|Twitter|WhatsApp|LinkedIn|Pinterest).*?(?:\n|$)",
    r"Leave a Reply[\s\S]*?(?=\[Official & External Links\]:|$)",
    r"Your email address will not be published\.",
    r"Cookie Policy.*?Privacy Policy",
    r"We use cookies to ensure you get the best experience.*?(?:Accept|Got it|Decline)",
    r"Follow us on (Facebook|Twitter|Instagram|Telegram|YouTube).*?(?:\n|$)",
    r"Related Posts[\s\S]*?(?=\[Official & External Links\]:|$)",
)


def clean_scholarship_text(text: str, max_chars: int = 10000) -> str:
    """Strip common aggregator social/comment boilerplate while keeping official links."""
    if not text:
        return ""

    cleaned = text
    for pattern in _GARBAGE_PATTERNS:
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


def build_evaluation_prompt(
    message_text: str,
    include_schema: bool = True,
    *,
    schema: dict[str, Any] | None = None,
    profile_text: str | None = None,
    tier: str = "strong",
    decision_hint: dict[str, Any] | None = None,
) -> str:
    """Build the canonical generative extraction + scoring prompt for any tier."""
    profile = (profile_text or getattr(config, "APPLICANT_PROFILE", "") or "").strip()

    schema_section = ""
    if include_schema:
        schema_obj = schema
        if schema_obj is None:
            from src.core.matcher import OpportunityExtraction

            schema_obj = OpportunityExtraction.model_json_schema()
        schema_json = json.dumps(schema_obj, indent=2)
        schema_section = f"\nOutput MUST be valid JSON exactly matching this schema:\n{schema_json}\n"

    hint_section = ""
    if decision_hint:
        hint_json = json.dumps(decision_hint, ensure_ascii=False)
        hint_section = f"\nSystem-1 Triage Context (tier={tier}): {hint_json}\n"

    return f"""
You are an expert AI scholarship and opportunity matcher.
Analyze the scholarship or academic opportunity below, extract its metadata, and evaluate it against the Applicant Profile.

Applicant Profile:
{profile}

{SCORING_RULES}

{EXTRACTION_RULES}
{hint_section}{schema_section}
Message to Analyze:
{message_text}
""".strip()


def build_decision_prompt(
    message_text: str,
    profile_text: str | None = None,
) -> str:
    """Build a compact System-1 typed-question prompt for HTTP decision models."""
    profile = (profile_text or getattr(config, "APPLICANT_PROFILE", "") or "").strip()
    cleaned = clean_scholarship_text(message_text, max_chars=4000)
    return f"""
Evaluate this opportunity for the applicant below by answering the typed decision questions in JSON only:
{{
  "is_opportunity_prob": 0.0..1.0,
  "field_fit": "strong" | "adjacent" | "unrelated",
  "field_fit_probs": {{"strong": float, "adjacent": float, "unrelated": float}},
  "fully_funded_prob": 0.0..1.0,
  "egypt_eligible_prob": 0.0..1.0,
  "gpa_clear_prob": 0.0..1.0,
  "priority_score": 1..5
}}

Applicant Summary:
{profile[:1200]}

Opportunity Text:
{cleaned}
""".strip()
