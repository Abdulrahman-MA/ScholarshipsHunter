"""Frozen gold dataset builder, PII redactor, and System-1 evaluation harness (Epic C1)."""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import tempfile
import time
from typing import Any, Callable, Literal

from urllib.parse import unquote, urlparse

from pydantic import BaseModel, Field

from src.ai.decisions import DecisionGate, DecisionResult
from src.ai.registry import load_model_registry
from src.core import dates, store


class DecisionLabels(BaseModel):
    """Expected System-1 binary/ordinal triage labels for a gold item."""

    is_opportunity: bool = True
    field_fit: Literal["strong", "adjacent", "unrelated"] = "adjacent"
    fully_funded: bool = False
    egypt_eligible: bool = True
    gpa_clear: bool = True
    priority: int = Field(default=3, ge=1, le=5)


class ExpectedExtraction(BaseModel):
    """Expected downstream generative extraction summary for a gold item."""

    category: Literal["Green", "Yellow", "Red"]
    match_score: int = Field(ge=0, le=100)
    opp_type: str = ""
    deadline: str = "Unspecified"
    funding: str = ""
    institution: str = ""


class GoldItem(BaseModel):
    """Frozen evaluation item with redacted synthetic text and expected labels."""

    gold_id: str
    canonical_key: str
    source: str
    text: str
    title: str = ""
    decision_labels: DecisionLabels
    expected: ExpectedExtraction


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_INTL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)(?:\(?\d{1,4}\)?[\s.-]?){2,4}\d{2,4}(?!\d)"
)
_PAREN_PHONE_RE = re.compile(
    r"(?<!\d)\(\d{2,4}\)\s?\d{3,4}[\s.-]?\d{3,4}(?!\d)"
)
_LABELED_PHONE_RE = re.compile(
    r"(?i)(\b(?:phone|tel|telephone|mobile|whatsapp|call)\s*[:#-]\s*)"
    r"\+?(?!\d{4}-\d{2}-\d{2}\b)[\d\s().-]{7,20}\d"
)
_EGYPT_MOBILE_RE = re.compile(r"(?<!\d)(?:\+?20|0)1[0125]\d{8}(?!\d)")
_LABELED_ID_RE = re.compile(
    r"(?i)\b(passport(?:\s+no\.?|\s+number)?|national\s+id|ssn|student\s+id)"
    r"\s*[:#-]\s*[A-Z0-9-]{5,20}\b"
)

_PERSONAL_NAME_PATTERNS = (
    re.compile(r"\bAbdulrahman\s+Mohamed\s+Anwar(?:'s)?\b", re.IGNORECASE),
    re.compile(r"\bAbdulrahman\s+Anwar(?:'s)?\b", re.IGNORECASE),
    re.compile(r"\bAbdulrahman(?:'s)?\b", re.IGNORECASE),
)

_NON_OPPORTUNITY_HINTS = (
    "not a scholarship",
    "not an opportunity",
    "blog post",
    "how to apply guide",
    "study tips",
    "newsletter",
    "page not found",
    "404",
    "broken link",
    "login required",
    "unrelated article",
)

_STRONG_FIELD_HINTS = (
    "theoretical physics",
    "high-energy physics",
    "high energy physics",
    "particle physics",
    "astrophysics",
    "cosmology",
    "general relativity",
    "plasma physics",
    "computational physics",
    "quantum information",
    "quantum mechanics",
    "quantum computing",
    "physics",
    "astronomy",
    "scientific computing",
    "applied mathematics",
    "applied math",
    "atmospheric",
    "meteorological",
    "ictp",
    "cern",
    "desy",
    "oist",
    "helmholtz",
    "perimeter institute",
)

_UNRELATED_FIELD_HINTS = (
    "medicine",
    "medical",
    "oncology",
    "cancer",
    "clinical",
    "surgery",
    "biomedical",
    "nursing",
    "pharmacy",
    "dentistry",
    "veterinary",
    "public health",
    "accounting",
    "finance",
    "economics",
    "civil engineering",
    "architecture",
    "humanities",
    "history",
    "literature",
    "linguistics",
    "fine arts",
    "journalism",
    "marketing",
    "business administration",
    "mba",
    "law",
    "llb",
    "llm",
    "public policy",
    "political science",
    "international relations",
    "diplomacy",
    "social work",
    "sociology",
    "psychology",
    "education",
    "theology",
    "hospitality",
    "tourism",
    "unrelated field",
    "electronics engineering",
)

_SELF_OR_PARTIAL_FUNDING_HINTS = (
    "self-funded",
    "self funded",
    "partial funding",
    "partially funded",
    "tuition waiver only",
    "tuition only",
    "no stipend",
    "unpaid",
    "fee required",
    "not fully funded",
    "half tuition",
)

_FULLY_FUNDED_HINTS = (
    "fully funded",
    "full funding",
    "full scholarship",
    "100% funded",
    "tuition and stipend",
    "living stipend",
    "monthly stipend",
    "erasmus mundus",
    "daad",
    "mext",
    "chevening",
    "fulbright",
    "dsu",
)

_EGYPT_INELIGIBLE_HINTS = (
    "ineligible nationality",
    "not open to egypt",
    "not eligible for egypt",
    "egypt is not eligible",
    "egypt not eligible",
    "egyptians are not eligible",
    "egyptian citizens are not eligible",
    "egyptian applicants are not eligible",
    "egyptian students are not eligible",
    "egypt is excluded",
    "excludes egypt",
    "eu/eea only",
    "eu citizens only",
    "european union citizens only",
    "us citizens only",
    "u.s. citizens only",
    "domestic students only",
    "home students only",
    "local students only",
    "uk nationals only",
    "citizens of the united states only",
    "restricted nationality",
    "nationality disqualifier",
    "citizenship restriction",
    "country restriction",
    "not an eligible country",
)

_NON_EGYPT_CITIZENS_ONLY_RE = re.compile(
    r"(?<!egyptian\s)\b(?:citizens?|nationals?|residents?)\s+only\b",
    re.IGNORECASE,
)

_EXCLUSIVE_REGION_RE = re.compile(
    r"\b(?:"
    r"(?:only\s+(?:open\s+to|for|available\s+to)|restricted\s+to|exclusively\s+for)\s+"
    r"(?:u\.?\s?s\.?|american|eu|european\s+union|eea|uk|british|australian|canadian|"
    r"domestic|local|home|german|french|swiss|dutch|japanese|chinese|indian|"
    r"swedish|norwegian|danish|finnish|italian|spanish|irish|new\s+zealand)\s+"
    r"(?:citizens?|nationals?|students?|residents?)|"
    r"must\s+be\s+(?:a\s+|an\s+)?(?:u\.?\s?s\.?|american|eu|european|uk|british|"
    r"australian|canadian|domestic|local)\s+(?:citizen|national|resident)"
    r")\b",
    re.IGNORECASE,
)

_NOT_ELIGIBLE_NATIONALITY_RE = re.compile(
    r"\b(?:egypt\w*|nationality|citizenship|country|countries|citizens?|nationals?|"
    r"international\s+students?|non[- ]eu|applicants?\s+from\s+egypt)\b[^.\n]{0,50}\bnot\s+eligible\b"
    r"|"
    r"\bnot\s+eligible\b[^.\n]{0,50}\b(?:egypt\w*|nationality|citizenship|country|countries|"
    r"citizens?|nationals?|non[- ]eu|eu\s+only|us\s+only|uk\s+only|domestic\s+only|restricted\s+to)\b",
    re.IGNORECASE,
)

_STRONG_FIELD_RE = re.compile(
    "|".join(rf"(?<!\w){re.escape(tok)}(?!\w)" for tok in _STRONG_FIELD_HINTS),
    re.IGNORECASE,
)

_UNRELATED_FIELD_RE = re.compile(
    "|".join(rf"(?<!\w){re.escape(tok)}(?!\w)" for tok in _UNRELATED_FIELD_HINTS),
    re.IGNORECASE,
)

_GPA_OR_DEGREE_BLOCK_HINTS = (
    "completed master",
    "master's degree required",
    "masters degree required",
    "requires a master",
    "requires master's",
    "phd required",
    "requires a phd",
    "postdoctoral",
    "gpa 3.5",
    "gpa of 3.5",
    "gpa >= 3.5",
    "3.7/4.0",
    "3.8/4.0",
    "first-class honours required",
    "first class honours required",
    "gpa too high",
    "gpa disqualifier",
)


def _attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def redact_text(text: str) -> str:
    """Redact emails, phone numbers, personal identifiers, and normalize whitespace."""
    if not text:
        return ""

    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _LABELED_PHONE_RE.sub(r"\1[REDACTED_PHONE]", cleaned)
    cleaned = _INTL_PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _PAREN_PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _EGYPT_MOBILE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _LABELED_ID_RE.sub(r"\1: [REDACTED_ID]", cleaned)
    for pat in _PERSONAL_NAME_PATTERNS:
        cleaned = pat.sub("[REDACTED_NAME]", cleaned)

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.split("\n")]
    normalized = "\n".join(lines)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _normalize_category(raw_cat: Any, score: int | None) -> Literal["Green", "Yellow", "Red"]:
    cat = str(raw_cat or "").strip().title()
    if cat in ("Green", "Yellow", "Red"):
        return cat  # type: ignore[return-value]
    if score is not None:
        if score >= 75:
            return "Green"
        if score >= 50:
            return "Yellow"
    return "Red"


def _normalize_score(raw_score: Any, category: Literal["Green", "Yellow", "Red"]) -> int:
    if raw_score is not None and str(raw_score).strip() != "":
        try:
            return max(0, min(100, int(round(float(str(raw_score).rstrip("%").strip())))))
        except (TypeError, ValueError):
            pass
    if category == "Green":
        return 80
    if category == "Yellow":
        return 60
    return 20


def _is_egypt_ineligible(title: str, institution: str, fields: str, rationale: str) -> bool:
    """Detect explicit non-Egypt or country-restricted eligibility signals carefully."""
    text = " ".join([title, institution, fields, rationale]).lower()
    if any(tok in text for tok in _EGYPT_INELIGIBLE_HINTS):
        return True
    if _NON_EGYPT_CITIZENS_ONLY_RE.search(text):
        return True
    if _EXCLUSIVE_REGION_RE.search(text):
        return True
    if _NOT_ELIGIBLE_NATIONALITY_RE.search(text):
        return True
    return False


def _derive_decision_labels(row: dict[str, Any]) -> DecisionLabels:
    category = row["category"]
    score = int(row["match_score"])
    title = str(row.get("title") or "")
    opp_type = str(row.get("opp_type") or "")
    institution = str(row.get("institution") or "")
    funding = str(row.get("funding") or "")
    fields = str(row.get("fields") or "")
    rationale = str(row.get("ai_rationale") or "")
    deadline = str(row.get("deadline") or "")

    combined = " ".join([title, opp_type, funding, fields, rationale]).lower()
    funding_low = funding.lower()
    # Derive field_fit strictly from public metadata (fields + title), never ai_rationale.
    fields_low = " ".join([fields, title]).lower()

    is_opportunity = True
    if any(tok in combined for tok in _NON_OPPORTUNITY_HINTS):
        is_opportunity = False
    elif deadline.strip().lower() == "closed" and score == 0:
        is_opportunity = False
    elif category == "Red" and score == 0 and not opp_type.strip() and not funding.strip():
        is_opportunity = False

    if _STRONG_FIELD_RE.search(fields_low):
        field_fit: Literal["strong", "adjacent", "unrelated"] = "strong"
    elif _UNRELATED_FIELD_RE.search(fields_low) or (
        category == "Red" and score < 20 and "physics" not in fields_low
    ):
        field_fit = "unrelated"
    else:
        field_fit = "adjacent"

    if any(tok in funding_low for tok in _SELF_OR_PARTIAL_FUNDING_HINTS) or any(
        tok in rationale.lower() for tok in _SELF_OR_PARTIAL_FUNDING_HINTS
    ):
        fully_funded = False
    elif any(tok in funding_low for tok in _FULLY_FUNDED_HINTS) or any(
        tok in rationale.lower() for tok in _FULLY_FUNDED_HINTS
    ):
        fully_funded = True
    else:
        fully_funded = score >= 70 and category == "Green"

    egypt_eligible = not _is_egypt_ineligible(title, institution, fields, rationale)

    gpa_clear = not any(tok in combined for tok in _GPA_OR_DEGREE_BLOCK_HINTS)
    if opp_type.strip().lower() in ("postdoc", "postdoctoral") and "b.sc" not in combined:
        gpa_clear = False

    if category == "Green" and score >= 85:
        priority = 5
    elif category == "Green" or score >= 75:
        priority = 4
    elif category == "Yellow":
        priority = 3
    elif score >= 25:
        priority = 2
    else:
        priority = 1

    return DecisionLabels(
        is_opportunity=is_opportunity,
        field_fit=field_fit,
        fully_funded=fully_funded,
        egypt_eligible=egypt_eligible,
        gpa_clear=gpa_clear,
        priority=priority,
    )


def _build_opportunity_text(row: dict[str, Any]) -> str:
    """Build gold evaluation text strictly from public metadata + raw document text (no LLM verdicts)."""
    parts: list[str] = []
    if row.get("title"):
        parts.append(f"Title: {row['title']}")
    if row.get("opp_type"):
        parts.append(f"Type: {row['opp_type']}")
    if row.get("institution"):
        parts.append(f"Institution/Country: {row['institution']}")
    if row.get("deadline"):
        parts.append(f"Deadline: {row['deadline']}")
    if row.get("funding"):
        parts.append(f"Funding: {row['funding']}")
    if row.get("fields"):
        parts.append(f"Eligible Fields: {row['fields']}")
    if row.get("web_source"):
        parts.append(f"Source: {row['web_source']}")
    if row.get("raw_text"):
        parts.append(f"Document Excerpt: {str(row['raw_text']).strip()[:2500]}")
    elif row.get("raw_summary"):
        parts.append(f"Additional Context: {row['raw_summary']}")
    if row.get("link"):
        parts.append(f"[Official & External Links]:\n{row['link']}")
    return redact_text("\n".join(parts))


def _connect_readonly(db_path: str) -> sqlite3.Connection:
    if db_path == ":memory:":
        conn = sqlite3.connect(db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        return conn
    abs_path = os.path.abspath(db_path)
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"Database file not found: {abs_path}")
    uri = f"{Path(abs_path).resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA query_only=ON;")
    return conn


def _allocate_proportional(counts: dict[str, int], target: int, rng: random.Random) -> dict[str, int]:
    """Allocate `target` picks proportionally across strata using largest-remainder rounding."""
    total_avail = sum(counts.values())
    if target <= 0 or total_avail <= 0:
        return {k: 0 for k in counts}
    if target >= total_avail:
        return dict(counts)

    exact = {k: (counts[k] * target) / total_avail for k in counts}
    alloc = {k: min(counts[k], int(math.floor(val))) for k, val in exact.items()}
    remainder = target - sum(alloc.values())
    if remainder > 0:
        ranked = sorted(
            counts.keys(),
            key=lambda k: (exact[k] - alloc[k], counts[k] - alloc[k], rng.random()),
            reverse=True,
        )
        for key in ranked:
            if remainder <= 0:
                break
            if alloc[key] < counts[key]:
                alloc[key] += 1
                remainder -= 1
    return alloc


def _sample_by_source(rows: list[dict[str, Any]], n: int, rng: random.Random) -> list[dict[str, Any]]:
    if n <= 0 or not rows:
        return []
    if n >= len(rows):
        return list(rows)

    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        src = str(row.get("web_source") or "Unknown").strip() or "Unknown"
        by_source.setdefault(src, []).append(row)

    counts = {src: len(bucket) for src, bucket in sorted(by_source.items())}
    alloc = _allocate_proportional(counts, n, rng)
    picked: list[dict[str, Any]] = []
    for src in sorted(by_source.keys()):
        bucket = list(by_source[src])
        k = alloc.get(src, 0)
        if k <= 0:
            continue
        if k >= len(bucket):
            picked.extend(bucket)
        else:
            picked.extend(rng.sample(bucket, k))
    return picked


def build_gold_v1_from_db(
    db_path: str | None = None,
    target_size: int = 300,
    seed: int = 20261103,
) -> list[GoldItem]:
    """Build deterministic, redacted, stratified ~300-item GoldItem set from SQLite."""
    resolved_db = store.get_db_path(db_path)
    if resolved_db != ":memory:" and not os.path.exists(resolved_db):
        raise FileNotFoundError(f"Database file not found: {resolved_db}")

    conn = _connect_readonly(resolved_db)
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "opportunities" not in tables:
            return []

        eval_cols: set[str] = set()
        if "evaluations" in tables:
            eval_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(evaluations)").fetchall()
            }

        raw_doc_cols: set[str] = set()
        if "raw_documents" in tables:
            raw_doc_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(raw_documents)").fetchall()
            }
        has_raw_docs = {"id", "canonical_key", "raw_text"}.issubset(raw_doc_cols)
        raw_doc_select = ", rd.raw_text AS raw_doc_text" if has_raw_docs else ""
        raw_doc_join = (
            """
                LEFT JOIN raw_documents rd
                    ON rd.id = (
                        SELECT rd2.id
                        FROM raw_documents rd2
                        WHERE rd2.canonical_key = o.canonical_key
                        ORDER BY rd2.id DESC
                        LIMIT 1
                    )
            """
            if has_raw_docs
            else ""
        )

        has_raw_json = "raw_json" in eval_cols
        raw_select = ", e.raw_json AS eval_raw_json" if has_raw_json else ""
        if "evaluations" in tables:
            query = f"""
                SELECT
                    o.*,
                    e.ai_rationale AS eval_rationale,
                    e.action_items AS eval_action_items,
                    e.funding AS eval_funding,
                    e.deadline AS eval_deadline,
                    e.match_score AS eval_match_score,
                    e.category AS eval_category
                    {raw_select}
                    {raw_doc_select}
                FROM opportunities o
                LEFT JOIN evaluations e
                    ON e.id = (
                        SELECT e2.id
                        FROM evaluations e2
                        WHERE e2.canonical_key = o.canonical_key
                        ORDER BY e2.evaluated_at DESC, e2.id DESC
                        LIMIT 1
                    )
                {raw_doc_join}
                ORDER BY o.canonical_key ASC, o.id ASC
            """
        else:
            query = f"""
                SELECT o.* {raw_doc_select}
                FROM opportunities o
                {raw_doc_join}
                ORDER BY o.canonical_key ASC, o.id ASC
            """

        db_rows = [dict(r) for r in conn.execute(query).fetchall()]

        # When clean_excel has purged Red rows from `opportunities`, supplement
        # from historical `evaluations` rows so Red calibration remains represented.
        if "evaluations" in tables and target_size > 0:
            existing_red_count = sum(
                1
                for r in db_rows
                if _normalize_category(
                    r.get("category") or r.get("eval_category"),
                    r.get("match_score") if isinstance(r.get("match_score"), int) else None,
                )
                == "Red"
            )
            red_quota = min(60, max(1, int(target_size) // 5))
            if existing_red_count < red_quota:
                seen_keys = {str(r.get("canonical_key") or "").strip() for r in db_rows}
                eval_red_query = f"""
                    SELECT
                        e.id AS id,
                        e.canonical_key AS canonical_key,
                        e.match_score AS match_score,
                        e.category AS category,
                        e.deadline AS deadline,
                        e.funding AS funding,
                        e.ai_rationale AS ai_rationale,
                        e.action_items AS action_items
                        {raw_select}
                    FROM evaluations e
                    WHERE e.id = (
                        SELECT e2.id
                        FROM evaluations e2
                        WHERE e2.canonical_key = e.canonical_key
                        ORDER BY e2.evaluated_at DESC, e2.id DESC
                        LIMIT 1
                    )
                      AND (
                        LOWER(COALESCE(e.category, '')) = 'red'
                        OR (e.match_score IS NOT NULL AND e.match_score < 50)
                      )
                    ORDER BY e.canonical_key ASC, e.id ASC
                """
                eval_red_candidates: list[dict[str, Any]] = []
                for erow in conn.execute(eval_red_query).fetchall():
                    d = dict(erow)
                    ck = str(d.get("canonical_key") or "").strip()
                    if not ck or ck in seen_keys:
                        continue
                    seen_keys.add(ck)
                    inferred_title = ""
                    inferred_inst = ""
                    inferred_link = ""
                    inferred_source = "Historical Evaluations"
                    if ck.startswith("nolink::"):
                        parts = ck.split("::")
                        if len(parts) >= 2:
                            inferred_title = parts[1].strip().title()
                        if len(parts) >= 3:
                            inferred_inst = parts[2].strip().title()
                    elif ck.startswith(("http://", "https://")):
                        inferred_link = ck
                        parsed_u = urlparse(ck)
                        host = (parsed_u.hostname or "").lower().removeprefix("www.")
                        if host:
                            inferred_source = host
                        segs = [s for s in parsed_u.path.split("/") if s]
                        slug = unquote(segs[-1]) if segs else host
                        slug = re.sub(r"\.[a-z0-9]{2,5}$", "", slug, flags=re.IGNORECASE)
                        inferred_title = re.sub(r"[-_+]+", " ", slug).strip().title()
                    d.setdefault("title", inferred_title)
                    d.setdefault("institution", inferred_inst)
                    d.setdefault("link", inferred_link)
                    d.setdefault("web_source", inferred_source)
                    d.setdefault("fields", "")
                    d.setdefault("opp_type", "")
                    eval_red_candidates.append(d)

                needed_reds = red_quota - existing_red_count
                if eval_red_candidates and needed_reds > 0:
                    red_rng = random.Random(seed)
                    db_rows.extend(_sample_by_source(eval_red_candidates, needed_reds, red_rng))
    finally:
        conn.close()

    if not db_rows or target_size <= 0:
        return []

    normalized_rows: list[dict[str, Any]] = []
    for raw in db_rows:
        raw_extra: dict[str, Any] = {}
        raw_json_str = raw.get("eval_raw_json")
        if isinstance(raw_json_str, str) and raw_json_str.strip():
            try:
                parsed = json.loads(raw_json_str)
                if isinstance(parsed, dict):
                    raw_extra = parsed
            except json.JSONDecodeError:
                pass

        raw_score = raw.get("match_score")
        if raw_score is None:
            raw_score = raw.get("eval_match_score")
        raw_cat = raw.get("category") or raw.get("eval_category")
        cat = _normalize_category(raw_cat, raw_score if isinstance(raw_score, int) else None)
        score = _normalize_score(raw_score, cat)
        cat = _normalize_category(raw_cat, score)

        title = str(raw.get("title") or raw_extra.get("opportunity_title") or "").strip()
        opp_type = str(raw.get("opp_type") or raw_extra.get("opportunity_type") or "").strip()
        institution = str(
            raw.get("institution") or raw_extra.get("institution_or_country") or ""
        ).strip()
        deadline = dates.normalize_deadline(
            raw.get("deadline") or raw.get("eval_deadline") or raw_extra.get("deadline") or ""
        )
        funding = str(
            raw.get("funding") or raw.get("eval_funding") or raw_extra.get("funding_status") or ""
        ).strip()

        fields_val = raw.get("fields") or ""
        if not fields_val and isinstance(raw_extra.get("fields_of_study"), list):
            fields_val = ", ".join(str(x).strip() for x in raw_extra["fields_of_study"] if str(x).strip())

        link = str(raw.get("link") or raw_extra.get("application_link") or "").strip()
        rationale = str(
            raw.get("ai_rationale") or raw.get("eval_rationale") or raw_extra.get("reasoning") or ""
        ).strip()
        action_items = str(
            raw.get("action_items") or raw.get("eval_action_items") or raw_extra.get("action_items") or ""
        ).strip()
        web_source = str(raw.get("web_source") or "Unknown").strip() or "Unknown"
        ckey = str(raw.get("canonical_key") or "").strip() or store.canonical_key_for_row(
            link, title, institution
        )

        extra_bits: list[str] = []
        for extra_k in ("summary", "description", "eligibility", "raw_text"):
            val = raw_extra.get(extra_k)
            if isinstance(val, str) and val.strip():
                extra_bits.append(val.strip()[:800])

        normalized_rows.append(
            {
                "id": raw.get("id", 0),
                "canonical_key": ckey,
                "category": cat,
                "match_score": score,
                "title": title,
                "opp_type": opp_type,
                "institution": institution,
                "deadline": deadline,
                "funding": funding,
                "fields": str(fields_val).strip(),
                "link": link,
                "ai_rationale": rationale,
                "action_items": action_items,
                "web_source": web_source,
                "raw_text": str(raw.get("raw_doc_text") or "").strip(),
                "raw_summary": " ".join(extra_bits),
            }
        )

    normalized_rows.sort(
        key=lambda r: (r["category"], r["web_source"], r["canonical_key"], int(r.get("id") or 0))
    )

    rng = random.Random(seed)
    total_cap = min(int(target_size), len(normalized_rows))

    reds = [r for r in normalized_rows if r["category"] == "Red"]
    greens = [r for r in normalized_rows if r["category"] == "Green"]
    yellows = [r for r in normalized_rows if r["category"] == "Yellow"]

    selected: list[dict[str, Any]] = []
    if len(reds) >= total_cap:
        selected.extend(_sample_by_source(reds, total_cap, rng))
    else:
        selected.extend(reds)
        remaining = total_cap - len(selected)
        gy_alloc = _allocate_proportional(
            {"Green": len(greens), "Yellow": len(yellows)},
            remaining,
            rng,
        )
        selected.extend(_sample_by_source(greens, gy_alloc.get("Green", 0), rng))
        selected.extend(_sample_by_source(yellows, gy_alloc.get("Yellow", 0), rng))

    selected.sort(key=lambda r: (r["canonical_key"], r["category"], r["title"]))

    gold_items: list[GoldItem] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(selected, start=1):
        key_digest = hashlib.sha1(row["canonical_key"].encode("utf-8")).hexdigest()[:8]
        gold_id = f"gold_v1_{idx:04d}_{key_digest}"
        while gold_id in seen_ids:
            gold_id = f"{gold_id}_{idx}"
        seen_ids.add(gold_id)

        text = _build_opportunity_text(row)
        if not text:
            text = redact_text(row["title"] or row["canonical_key"])

        gold_items.append(
            GoldItem(
                gold_id=gold_id,
                canonical_key=row["canonical_key"],
                source=row["web_source"],
                text=text,
                title=redact_text(row["title"]),
                decision_labels=_derive_decision_labels(row),
                expected=ExpectedExtraction(
                    category=row["category"],
                    match_score=row["match_score"],
                    opp_type=row["opp_type"],
                    deadline=row["deadline"] or "Unspecified",
                    funding=row["funding"],
                    institution=row["institution"],
                ),
            )
        )

    gold_items.sort(key=lambda item: (item.gold_id, item.canonical_key))
    return gold_items


def compute_gold_sha256(path: str | Path) -> str:
    """Compute SHA-256 hex digest of a gold JSONL file."""
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{target.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _default_manifest_path(gold_path: Path) -> Path:
    return gold_path.with_name(f"{gold_path.stem}.manifest.json")


def write_frozen_gold_set(
    items: list[GoldItem],
    output_path: str | Path = "data/gold/gold_v1.jsonl",
    manifest_path: str | Path | None = None,
) -> dict[str, Any]:
    """Atomically write sorted GoldItems JSONL and companion SHA-256 manifest."""
    out_path = Path(output_path)
    man_path = Path(manifest_path) if manifest_path is not None else _default_manifest_path(out_path)

    sorted_items = sorted(items, key=lambda item: (item.gold_id, item.canonical_key))
    jsonl_body = "".join(item.model_dump_json() + "\n" for item in sorted_items)
    _atomic_write_text(out_path, jsonl_body)

    sha256 = compute_gold_sha256(out_path)
    by_category: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for item in sorted_items:
        by_category[item.expected.category] = by_category.get(item.expected.category, 0) + 1
        src = item.source or "Unknown"
        by_source[src] = by_source.get(src, 0) + 1

    manifest = {
        "version": 1,
        "count": len(sorted_items),
        "sha256": sha256,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "gold_file": out_path.name,
        "strata": {
            "by_category": dict(sorted(by_category.items())),
            "by_source": dict(sorted(by_source.items())),
        },
    }
    _atomic_write_text(man_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")

    return {
        **manifest,
        "output_path": str(out_path),
        "manifest_path": str(man_path),
    }


def load_gold_set(
    path: str | Path = "data/gold/gold_v1.jsonl",
    manifest_path: str | Path | None = None,
    verify_hash: bool = True,
) -> list[GoldItem]:
    """Load GoldItems from JSONL, optionally enforcing SHA-256 verification against manifest."""
    gold_path = Path(path)
    if not gold_path.exists():
        raise FileNotFoundError(f"Gold set file not found: {gold_path}")

    man_path = Path(manifest_path) if manifest_path is not None else _default_manifest_path(gold_path)
    if verify_hash:
        if not man_path.exists():
            raise FileNotFoundError(f"Gold manifest missing: {man_path}")
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
        expected_sha = str(manifest.get("sha256") or "").strip().lower()
        if not expected_sha:
            raise ValueError(f"Gold manifest missing sha256 digest: {man_path}")
        actual_sha = compute_gold_sha256(gold_path).lower()
        if actual_sha != expected_sha:
            raise ValueError(
                f"Gold set SHA-256 mismatch for {gold_path}: expected {expected_sha}, got {actual_sha}"
            )

    items: list[GoldItem] = []
    with open(gold_path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            items.append(GoldItem.model_validate_json(line))
    return items


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = rank - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _resolve_tier_item_costs(registry: Any) -> tuple[float, float, dict[str, float]]:
    """Compute per-item USD cost estimates from models.yaml rates (~700 prompt + ~180 completion)."""
    prompt_toks = 700.0
    completion_toks = 180.0
    total_toks = prompt_toks + completion_toks

    gen_tier = _attr_or_key(registry, "generative_tier")
    fast_list = _attr_or_key(gen_tier, "fast_extractors", []) or []
    strong_list = _attr_or_key(gen_tier, "strong_extractors", []) or []
    decision_list = _attr_or_key(registry, "decision_tier", []) or []

    def _first_enabled_cost(specs: list[Any], default_p: float, default_c: float) -> float:
        for spec in specs:
            if _attr_or_key(spec, "enabled", True):
                p_rate = float(_attr_or_key(spec, "cost_per_1k_prompt", default_p) or 0.0)
                c_rate = float(_attr_or_key(spec, "cost_per_1k_completion", default_c) or 0.0)
                return (prompt_toks / 1000.0) * p_rate + (completion_toks / 1000.0) * c_rate
        return (prompt_toks / 1000.0) * default_p + (completion_toks / 1000.0) * default_c

    fast_item_cost = _first_enabled_cost(fast_list, 0.00005, 0.00008)
    strong_item_cost = _first_enabled_cost(strong_list, 0.00059, 0.00079)

    decision_costs: dict[str, float] = {}
    for spec in decision_list:
        backend = str(_attr_or_key(spec, "backend", "") or "")
        name = str(_attr_or_key(spec, "name", "") or "")
        rate = float(_attr_or_key(spec, "cost_per_1k_tokens", 0.0) or 0.0)
        item_cost = (total_toks / 1000.0) * rate
        if backend:
            decision_costs.setdefault(backend, item_cost)
        if name:
            decision_costs[name] = item_cost

    return fast_item_cost, strong_item_cost, decision_costs


def _call_extract_fn(extract_fn: Callable[..., Any], item: GoldItem, decision: DecisionResult) -> Any:
    try:
        sig = inspect.signature(extract_fn)
        params = sig.parameters
        if "decision" in params:
            return extract_fn(item.text, decision=decision)
        if "item" in params:
            return extract_fn(item.text, item=item)
        if len(params) >= 2:
            return extract_fn(item.text, decision)
    except (TypeError, ValueError):
        pass
    return extract_fn(item.text)


def _normalize_extraction_dict(res: Any) -> dict[str, Any] | None:
    if res is None:
        return None
    if isinstance(res, tuple) and len(res) >= 1:
        res = res[0]
    if res is None:
        return None
    if hasattr(res, "extraction"):
        res = getattr(res, "extraction")
        if res is None:
            return None
    if isinstance(res, BaseModel):
        return res.model_dump()
    if isinstance(res, dict):
        return res
    return None


def evaluate_gold_harness(
    gold_items: list[GoldItem],
    gate: DecisionGate | Any | None = None,
    registry: Any | None = None,
    extract_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run System-1 gate (and optional extractor) over frozen gold items and compute C1 metrics."""
    reg = registry if registry is not None else load_model_registry()
    active_gate = gate if gate is not None else DecisionGate(registry=reg)

    thresholds = _attr_or_key(reg, "thresholds")
    false_negative_budget = float(_attr_or_key(thresholds, "false_negative_budget", 0.02) or 0.02)

    total = len(gold_items)
    reject_count = 0
    accept_count = 0
    escalate_count = 0

    green_total = 0
    green_false_negatives = 0
    qualified_total = 0
    is_opportunity_false_negatives = 0

    is_opp_correct = 0
    field_fit_correct = 0
    fully_funded_correct = 0
    brier_sum = 0.0

    latencies_ms: list[float] = []
    decision_cost_sum = 0.0
    backends_used: dict[str, int] = {}

    fast_item_cost, strong_item_cost, decision_cost_map = _resolve_tier_item_costs(reg)

    extraction_evaluated = 0
    ext_cat_correct = 0
    ext_type_correct = 0
    ext_deadline_correct = 0
    ext_funding_correct = 0
    ext_inst_correct = 0

    for item in gold_items:
        t0 = time.perf_counter()
        res = active_gate.decide(item.text)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        res_lat = float(_attr_or_key(res, "latency_ms", 0.0) or 0.0)
        latencies_ms.append(res_lat if res_lat > 0.0 else elapsed_ms)

        route = str(_attr_or_key(res, "route", "escalate") or "escalate").lower()
        if route == "reject":
            reject_count += 1
        elif route == "accept":
            accept_count += 1
        else:
            route = "escalate"
            escalate_count += 1

        backend = str(_attr_or_key(res, "backend", "unknown") or "unknown")
        backends_used[backend] = backends_used.get(backend, 0) + 1
        decision_cost_sum += float(decision_cost_map.get(backend, 0.0))

        is_green = item.expected.category == "Green"
        is_qualified = is_green or (
            item.decision_labels.is_opportunity and item.expected.match_score >= 70
        )
        if is_green:
            green_total += 1
        if is_qualified:
            qualified_total += 1

        if route == "reject":
            if is_green:
                green_false_negatives += 1
            if is_qualified:
                is_opportunity_false_negatives += 1

        pred_is_opp = float(_attr_or_key(res, "is_opportunity_prob", 0.5) or 0.0) >= 0.5
        if pred_is_opp == item.decision_labels.is_opportunity:
            is_opp_correct += 1

        pred_fit = str(_attr_or_key(res, "field_fit", "adjacent") or "adjacent")
        if pred_fit == item.decision_labels.field_fit:
            field_fit_correct += 1

        pred_funded = float(_attr_or_key(res, "fully_funded_prob", 0.5) or 0.0) >= 0.5
        if pred_funded == item.decision_labels.fully_funded:
            fully_funded_correct += 1

        qual_prob = float(_attr_or_key(res, "qualified_prob", 0.5) or 0.0)
        qual_prob = max(0.0, min(1.0, qual_prob))
        target_y = 1.0 if item.expected.match_score >= 70 else 0.0
        brier_sum += (qual_prob - target_y) ** 2

        if extract_fn is not None and route != "reject":
            ext_dict = _normalize_extraction_dict(_call_extract_fn(extract_fn, item, res))
            if ext_dict is not None:
                extraction_evaluated += 1
                if str(ext_dict.get("category", "")).strip().title() == item.expected.category:
                    ext_cat_correct += 1
                exp_type = item.expected.opp_type.strip().lower()
                got_type = str(ext_dict.get("opportunity_type", ext_dict.get("opp_type", ""))).strip().lower()
                if (not exp_type and not got_type) or (exp_type and (exp_type in got_type or got_type in exp_type)):
                    ext_type_correct += 1
                exp_dl = dates.normalize_deadline(item.expected.deadline)
                got_dl = dates.normalize_deadline(str(ext_dict.get("deadline", "")))
                if exp_dl == got_dl:
                    ext_deadline_correct += 1
                exp_fund = item.expected.funding.strip().lower()
                got_fund = str(ext_dict.get("funding_status", ext_dict.get("funding", ""))).strip().lower()
                if (not exp_fund and not got_fund) or (exp_fund and (exp_fund in got_fund or got_fund in exp_fund)):
                    ext_funding_correct += 1
                exp_inst = item.expected.institution.strip().lower()
                got_inst = str(ext_dict.get("institution_or_country", ext_dict.get("institution", ""))).strip().lower()
                if (not exp_inst and not got_inst) or (exp_inst and (exp_inst in got_inst or got_inst in exp_inst)):
                    ext_inst_correct += 1

    denom = max(1, total)
    lat_sorted = sorted(latencies_ms)
    mean_latency = sum(lat_sorted) / denom if total else 0.0
    p50_latency = _percentile(lat_sorted, 50.0)
    p95_latency = _percentile(lat_sorted, 95.0)

    green_fnr = green_false_negatives / max(1, green_total)
    overall_fnr = is_opportunity_false_negatives / denom
    false_negative_rate = green_fnr if green_total > 0 else overall_fnr

    tier_shares = {
        "decision_reject_pct": round(100.0 * reject_count / denom, 2),
        "decision_escalate_pct": round(100.0 * escalate_count / denom, 2),
        "fast_tier_pct": round(100.0 * accept_count / denom, 2),
        "strong_tier_pct": round(100.0 * escalate_count / denom, 2),
    }

    est_120b_only_cost = round(total * strong_item_cost, 6)
    est_tiered_cost = round(
        decision_cost_sum + accept_count * fast_item_cost + escalate_count * strong_item_cost,
        6,
    )
    cost_reduction_pct = (
        round(100.0 * (1.0 - est_tiered_cost / est_120b_only_cost), 2)
        if est_120b_only_cost > 0
        else 0.0
    )

    metrics: dict[str, Any] = {
        "total_items": total,
        "reject_count": reject_count,
        "accept_count": accept_count,
        "escalate_count": escalate_count,
        "tier_shares": tier_shares,
        "escalation_rate": round(escalate_count / denom, 4),
        "green_total": green_total,
        "qualified_total": qualified_total,
        "green_false_negatives": green_false_negatives,
        "is_opportunity_false_negatives": is_opportunity_false_negatives,
        "false_negative_rate": round(false_negative_rate, 4),
        "green_false_negative_rate": round(green_fnr, 4),
        "overall_false_negative_rate": round(overall_fnr, 4),
        "false_negative_budget": false_negative_budget,
        "within_error_budget": bool(false_negative_rate <= false_negative_budget),
        "is_opportunity_accuracy": round(is_opp_correct / denom, 4),
        "field_fit_accuracy": round(field_fit_correct / denom, 4),
        "fully_funded_accuracy": round(fully_funded_correct / denom, 4),
        "brier_score": round(brier_sum / denom, 4),
        "mean_latency_ms": round(mean_latency, 3),
        "p50_latency_ms": round(p50_latency, 3),
        "p95_latency_ms": round(p95_latency, 3),
        "estimated_120b_only_cost_usd": est_120b_only_cost,
        "estimated_tiered_cost_usd": est_tiered_cost,
        "cost_reduction_pct": cost_reduction_pct,
        "backends_used": backends_used,
    }

    if extract_fn is not None:
        ext_denom = max(1, extraction_evaluated)
        metrics["extraction_field_accuracy"] = {
            "evaluated_items": extraction_evaluated,
            "category_accuracy": round(ext_cat_correct / ext_denom, 4),
            "opp_type_accuracy": round(ext_type_correct / ext_denom, 4),
            "deadline_accuracy": round(ext_deadline_correct / ext_denom, 4),
            "funding_accuracy": round(ext_funding_correct / ext_denom, 4),
            "institution_accuracy": round(ext_inst_correct / ext_denom, 4),
        }

    return metrics


def render_eval_report_markdown(metrics: dict[str, Any]) -> str:
    """Render a concise Markdown report from C1 evaluation harness metrics."""
    tier_shares = metrics.get("tier_shares") or {}
    backends_used = metrics.get("backends_used") or {}
    backends_summary = (
        ", ".join(f"{k}={v}" for k, v in sorted(backends_used.items()))
        if isinstance(backends_used, dict) and backends_used
        else "none"
    )
    used_live_backends = (
        sorted(b for b in backends_used if b != "local_calibrated")
        if isinstance(backends_used, dict)
        else []
    )
    if isinstance(backends_used, dict) and backends_used and not used_live_backends:
        backend_mode_note = (
            "Ran offline with `local_calibrated` (`heuristic-v1`) only; "
            "live Laya/Kev/Jev decision backends were not exercised."
        )
    elif used_live_backends and isinstance(backends_used, dict) and "local_calibrated" in backends_used:
        backend_mode_note = (
            f"Mixed live ({', '.join(used_live_backends)}) and `local_calibrated` (`heuristic-v1`) fallback."
        )
    elif used_live_backends:
        backend_mode_note = f"Live decision backend(s) exercised: {', '.join(used_live_backends)}."
    else:
        backend_mode_note = "No decision backends recorded."

    ext_acc = metrics.get("extraction_field_accuracy")
    if isinstance(ext_acc, dict):
        cost_note = (
            "Cost estimates use fixed per-item token modeling (`700` prompt / `180` completion tokens "
            "from `models.yaml`); generative `extract_fn` was executed for non-rejected items."
        )
    else:
        cost_note = (
            "Cost estimates use fixed per-item token modeling (`700` prompt / `180` completion tokens "
            "from `models.yaml`) with no live generative calls (no `extract_fn` was run)."
        )

    lines = [
        "# Gold Set Evaluation Report (C1)",
        "",
        f"- **Total Items:** `{metrics.get('total_items', 0)}`",
        f"- **Backends Used:** `{backends_summary}`",
        f"- **Backend Mode:** {backend_mode_note}",
        f"- **Routes:** `reject={metrics.get('reject_count', 0)}`, `accept={metrics.get('accept_count', 0)}`, `escalate={metrics.get('escalate_count', 0)}`",
        f"- **Escalation Rate:** `{float(metrics.get('escalation_rate', 0.0)):.2%}`",
        f"- **Within Error Budget:** `{bool(metrics.get('within_error_budget', False))}` (FNR `{float(metrics.get('false_negative_rate', 0.0)):.2%}` <= budget `{float(metrics.get('false_negative_budget', 0.02)):.2%}`)",
        "",
        "## Tier Shares",
        "",
        f"- **Decision Reject (%):** `{float(tier_shares.get('decision_reject_pct', 0.0)):.2f}%`",
        f"- **Fast Tier (%):** `{float(tier_shares.get('fast_tier_pct', 0.0)):.2f}%`",
        f"- **Strong Tier / Escalate (%):** `{float(tier_shares.get('strong_tier_pct', 0.0)):.2f}%`",
        "",
        "## Accuracy, Calibration & Error Budget",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Green False Negatives | {int(metrics.get('green_false_negatives', 0))} / {int(metrics.get('green_total', 0))} |",
        f"| Qualified/Opportunity False Negatives | {int(metrics.get('is_opportunity_false_negatives', 0))} / {int(metrics.get('qualified_total', 0))} |",
        f"| False Negative Rate (Green) | {float(metrics.get('false_negative_rate', 0.0)):.4f} |",
        f"| `is_opportunity` Accuracy | {float(metrics.get('is_opportunity_accuracy', 0.0)):.4f} |",
        f"| `field_fit` Accuracy | {float(metrics.get('field_fit_accuracy', 0.0)):.4f} |",
        f"| `fully_funded` Accuracy | {float(metrics.get('fully_funded_accuracy', 0.0)):.4f} |",
        f"| Brier Score (`qualified_prob`) | {float(metrics.get('brier_score', 0.0)):.4f} |",
        "",
        "## Latency & Cost Comparison",
        "",
        f"- **Latency (ms):** `mean={float(metrics.get('mean_latency_ms', 0.0)):.3f}`, `p50={float(metrics.get('p50_latency_ms', 0.0)):.3f}`, `p95={float(metrics.get('p95_latency_ms', 0.0)):.3f}`",
        f"- **Estimated 120B-Only Cost (USD):** `${float(metrics.get('estimated_120b_only_cost_usd', 0.0)):.6f}`",
        f"- **Estimated Tiered Cost (USD):** `${float(metrics.get('estimated_tiered_cost_usd', 0.0)):.6f}`",
        f"- **Estimated Cost Reduction:** `{float(metrics.get('cost_reduction_pct', 0.0)):.2f}%`",
        f"- **Cost Modeling Note:** {cost_note}",
    ]

    if isinstance(ext_acc, dict):
        lines.extend(
            [
                "",
                "## Extraction Field Accuracy",
                "",
                f"- **Evaluated Items:** `{ext_acc.get('evaluated_items', 0)}`",
                f"- **Category Accuracy:** `{float(ext_acc.get('category_accuracy', 0.0)):.4f}`",
                f"- **Type Accuracy:** `{float(ext_acc.get('opp_type_accuracy', 0.0)):.4f}`",
                f"- **Deadline Accuracy:** `{float(ext_acc.get('deadline_accuracy', 0.0)):.4f}`",
                f"- **Funding Accuracy:** `{float(ext_acc.get('funding_accuracy', 0.0)):.4f}`",
                f"- **Institution Accuracy:** `{float(ext_acc.get('institution_accuracy', 0.0)):.4f}`",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def write_eval_report(output_path: str | Path, metrics: dict[str, Any]) -> Path:
    """Atomically write the Markdown evaluation report to `output_path`."""
    target = Path(output_path)
    _atomic_write_text(target, render_eval_report_markdown(metrics))
    return target
