"""Local read-only opportunity requirement extraction, checklist evaluation, and RFC 5545 ICS export."""

from __future__ import annotations

from collections.abc import Sequence
import datetime as dt
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.assist.profiles import ApplicantProfileData
from src.core import config
from src.core import dates

_CLOSED_STATUSES = {"done", "applied", "completed", "submitted", "delete", "deleted", "skip", "skipped", "dismiss", "dismissed"}

_GENERIC_FIELD_STOPWORDS = frozenset(
    {
        "and",
        "or",
        "of",
        "in",
        "for",
        "the",
        "a",
        "an",
        "to",
        "with",
        "science",
        "sciences",
        "research",
        "study",
        "studies",
        "program",
        "programs",
        "fellowship",
        "fellowships",
        "scholarship",
        "scholarships",
        "degree",
        "degrees",
        "msc",
        "phd",
        "postdoc",
        "internship",
        "all",
        "any",
        "open",
        "international",
        "graduate",
        "doctoral",
        "master",
        "masters",
        "bachelor",
        "bachelors",
    }
)

_RE_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_DEADLINE_LINE = re.compile(
    r"(?:application\s+deadline|deadline|closing\s+date|apply\s+by|due\s+date)\s*[:\-]\s*([^\n\r;]+)",
    re.IGNORECASE,
)
_RE_NO_FEE = re.compile(
    r"\b(?:no\s+application\s+fee|application\s+fee\s*[:\-]?\s*(?:none|0|nil|waived)|fee[\s\-]free|free\s+to\s+apply|no\s+fee)\b",
    re.IGNORECASE,
)
_RE_FEE_WAIVER = re.compile(r"\bfee\s+waiver(?:s)?\s+(?:available|possible|granted|upon\s+request)\b", re.IGNORECASE)
_FEE_NUM_PAT = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,3}(?:\.\d{3})+,\d{1,2}|\d+(?:[.,]\d{1,2})?)"
_RE_FEE_AMOUNT_AFTER = re.compile(
    r"(?:application|admission|processing|registration)\s+fee(?:\s+is|\s+of|\s*[:\-])?\s*"
    rf"([€$£]\s*{_FEE_NUM_PAT}|{_FEE_NUM_PAT}\s*(?:USD|EUR|GBP|CAD|AUD|CHF))",
    re.IGNORECASE,
)
_RE_FEE_AMOUNT_BEFORE = re.compile(
    rf"([€$£]\s*{_FEE_NUM_PAT}|{_FEE_NUM_PAT}\s*(?:USD|EUR|GBP|CAD|AUD|CHF))\s+"
    r"(?:non-refundable\s+)?(?:application|admission|processing)\s+fee",
    re.IGNORECASE,
)
_RE_FEE_GENERIC = re.compile(r"\b(?:application|admission|processing)\s+fee\b", re.IGNORECASE)
_RE_CURRENCY_NUM = re.compile(rf"([€$£])?\s*({_FEE_NUM_PAT})\s*(USD|EUR|GBP|CAD|AUD|CHF)?", re.IGNORECASE)
_RE_COMMA_THOUSANDS = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?$")
_RE_DOT_THOUSANDS_COMMA_DEC = re.compile(r"^\d{1,3}(?:\.\d{3})+,\d{1,2}$")

_RE_FULL_FUNDING = re.compile(
    r"\b(?:fully[\s\-]+funded|full[\s\-]+funding|full[\s\-]+scholarship|full[\s\-]+tuition\s*(?:\+|and)\s*(?:stipend|living)|"
    r"tuition\s+waiver\s+and\s+(?:monthly\s+)?stipend|100%\s+(?:tuition|funded)|monthly\s+stipend|living\s+allowance|salary\s+provided)\b",
    re.IGNORECASE,
)
_RE_PARTIAL_FUNDING = re.compile(
    r"\b(?:partial(?:ly)?[\s\-]+funded|partial[\s\-]+funding|partial[\s\-]+scholarship|tuition\s+waiver\s+only|"
    r"tuition\s+discount|fee\s+reduction|co[\s\-]?funded)\b",
    re.IGNORECASE,
)
_RE_UNFUNDED = re.compile(r"\b(?:unfunded|self[\s\-]?funded|no\s+funding|tuition\s+payable\s+by\s+student)\b", re.IGNORECASE)

_RE_IELTS = re.compile(r"\bIELTS(?:\s*(?:Academic|score|minimum|min|>=|:)?\s*(\d(?:\.\d)?))?\b", re.IGNORECASE)
_RE_TOEFL = re.compile(r"\bTOEFL(?:\s*(?:iBT|score|minimum|min|>=|:)?\s*(\d{2,3}))?\b", re.IGNORECASE)
_RE_GRE = re.compile(r"\bGRE(?:\s*(?:General|Subject|score|minimum|min|>=|:)?\s*(\d{3}))?\b", re.IGNORECASE)
_RE_DUOLINGO = re.compile(r"\bDuolingo\s+English\s+Test\b|\bDET\s+score\b", re.IGNORECASE)
_RE_ENGLISH_PROF = re.compile(r"\b(?:english\s+proficiency|proof\s+of\s+english|english\s+language\s+certificate)\b", re.IGNORECASE)

_RE_CITIZENSHIP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Open to all nationalities", re.compile(r"\b(?:all\s+nationalities|any\s+nationality|open\s+to\s+(?:all\s+)?international\s+students|worldwide)\b", re.IGNORECASE)),
    ("EU/EEA citizens only", re.compile(r"\b(?:EU(?:/EEA)?\s+(?:citizens|nationals|students)\s+only|citizens\s+of\s+EU\s+member\s+states)\b", re.IGNORECASE)),
    ("US citizens or permanent residents only", re.compile(r"\b(?:U\.?S\.?\s+citizens(?:\s+(?:and|or)\s+permanent\s+residents)?\s+only|domestic\s+US\s+applicants\s+only)\b", re.IGNORECASE)),
    ("Developing country nationals", re.compile(r"\b(?:developing\s+countr(?:y|ies)|global\s+south|low[\s\-]+income\s+countr(?:y|ies))\b", re.IGNORECASE)),
    ("UK/Home students only", re.compile(r"\b(?:UK\s+(?:citizens|home\s+students)\s+only)\b", re.IGNORECASE)),
    ("Non-EU international applicants", re.compile(r"\bnon[\s\-]?EU\s+(?:students|applicants|citizens)\b", re.IGNORECASE)),
)

_DOCUMENT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CV", re.compile(r"\b(?:cv|curriculum\s+vitae|resume|r[eé]sum[eé])\b", re.IGNORECASE)),
    ("Transcript", re.compile(r"\b(?:transcripts?|academic\s+records?|grade\s+reports?|mark\s*sheets?)\b", re.IGNORECASE)),
    ("Bachelor Degree Certificate", re.compile(r"\b(?:bachelor(?:'s)?\s+(?:degree\s+)?(?:certificate|diploma)|undergraduate\s+diploma|degree\s+certificate)\b", re.IGNORECASE)),
    ("Master Degree Certificate", re.compile(r"\b(?:master(?:'s)?\s+(?:degree\s+)?(?:certificate|diploma)|msc\s+(?:degree\s+)?(?:certificate|diploma))\b", re.IGNORECASE)),
    ("Recommendation Letters", re.compile(r"\b(?:recommendation\s+letters?|letters?\s+of\s+(?:recommendation|reference)|reference\s+letters?|referees?|lors?)\b", re.IGNORECASE)),
    ("SOP", re.compile(r"\b(?:sop|statement\s+of\s+purpose|motivation\s+letter|letter\s+of\s+motivation|personal\s+statement|cover\s+letter)\b", re.IGNORECASE)),
    ("Research Proposal", re.compile(r"\b(?:research\s+proposal|research\s+plan|project\s+proposal|research\s+statement)\b", re.IGNORECASE)),
    ("IELTS Certificate", re.compile(r"\bielts\b", re.IGNORECASE)),
    ("TOEFL Score Report", re.compile(r"\btoefl\b", re.IGNORECASE)),
    ("GRE Score Report", re.compile(r"\bgre\b", re.IGNORECASE)),
    ("English Proficiency Certificate", re.compile(r"\b(?:english\s+proficiency|english\s+language\s+certificate|proof\s+of\s+english)\b", re.IGNORECASE)),
    ("Passport Copy", re.compile(r"\b(?:passport(?:\s+copy)?|national\s+id)\b", re.IGNORECASE)),
    ("Writing Sample", re.compile(r"\b(?:writing\s+sample|publications?\s+list)\b", re.IGNORECASE)),
    ("Portfolio", re.compile(r"\bportfolio\b", re.IGNORECASE)),
)


class ChecklistItem(BaseModel):
    """Single actionable item in an application readiness checklist."""

    key: str
    label: str
    category: str
    required: bool = True
    status: Literal["ready", "missing", "verify", "optional"]
    note: str = ""


class GapItem(BaseModel):
    """Identified eligibility, requirement, or document gap for a profile."""

    code: str
    severity: Literal["blocker", "warning", "info"]
    title: str
    detail: str


class ExtractedRequirements(BaseModel):
    """Normalized structured requirements parsed from an opportunity and raw text."""

    deadline: str
    deadline_raw: str
    fee_amount: str
    fee_required: bool
    funding_type: str
    required_degrees: list[str] = Field(default_factory=list)
    required_documents: list[str] = Field(default_factory=list)
    required_tests: list[str] = Field(default_factory=list)
    citizenship_note: str = ""


class ApplicationChecklist(BaseModel):
    """Complete tailored application checklist and readiness report."""

    canonical_key: str
    title: str
    institution: str
    link: str
    profile_id: str
    requirements: ExtractedRequirements
    items: list[ChecklistItem] = Field(default_factory=list)
    gaps: list[GapItem] = Field(default_factory=list)
    readiness_score: int
    eligible: bool
    next_steps: list[str] = Field(default_factory=list)


def _opp_str(opportunity: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = opportunity.get(key)
        if val is not None:
            text = str(val).strip()
            if text:
                return text
    return ""


def _parse_fee_usd(fee_text: str) -> float | None:
    match = _RE_CURRENCY_NUM.search(fee_text or "")
    if not match:
        return None
    symbol, num_raw, code = match.groups()
    try:
        if _RE_COMMA_THOUSANDS.match(num_raw):
            amount = float(num_raw.replace(",", ""))
        elif _RE_DOT_THOUSANDS_COMMA_DEC.match(num_raw):
            amount = float(num_raw.replace(".", "").replace(",", "."))
        elif "," in num_raw and "." not in num_raw:
            _, dec_part = num_raw.rsplit(",", 1)
            if len(dec_part) in (1, 2):
                amount = float(num_raw.replace(",", "."))
            else:
                amount = float(num_raw.replace(",", ""))
        else:
            amount = float(num_raw.replace(",", ""))
    except ValueError:
        return None
    curr = (code or symbol or "USD").upper()
    rates = {
        "$": 1.0,
        "USD": 1.0,
        "€": 1.1,
        "EUR": 1.1,
        "£": 1.28,
        "GBP": 1.28,
        "CAD": 0.74,
        "AUD": 0.66,
        "CHF": 1.12,
    }
    return amount * rates.get(curr, 1.0)


def _is_test_waived_or_optional(test_name: str, text: str) -> bool:
    escaped = re.escape(test_name)
    patterns = (
        rf"\b{escaped}\s+(?:is\s+)?(?:optional|not\s+required|waived|exempt)\b",
        rf"\bno\s+{escaped}\s+required\b",
        rf"\bwithout\s+{escaped}\b",
    )
    return any(re.search(pat, text, re.IGNORECASE) for pat in patterns)


def _extract_degrees(opp_type: str, title: str, combined_text: str) -> list[str]:
    degrees: list[str] = []

    def _add(label: str) -> None:
        if label not in degrees:
            degrees.append(label)

    type_and_title = f"{opp_type} {title}".strip()
    if re.search(r"\bdirect\s+phd\b|\bb\.?sc\.?\s*(?:to|/|-)\s*phd\b", combined_text, re.IGNORECASE):
        _add("Direct PhD")
        _add("B.Sc.")
    if re.search(r"\bpostdoc(?:toral)?\b", type_and_title, re.IGNORECASE) or re.search(
        r"\bpostdoctoral\s+(?:fellow|position|researcher)\b", combined_text, re.IGNORECASE
    ):
        _add("Postdoc")
        _add("PhD")
    if re.search(r"\b(?:m\.?sc\.?|master(?:'s)?)\s+(?:degree\s+)?(?:required|mandatory|prerequisite|holders?)\b|\brequires?\s+(?:a\s+)?(?:m\.?sc\.?|master(?:'s)?)\b", combined_text, re.IGNORECASE):
        _add("M.Sc.")
    if re.search(r"\b(?:b\.?sc\.?|bachelor(?:'s)?)\s+(?:degree\s+)?(?:required|mandatory|prerequisite|holders?|accepted)\b|\brequires?\s+(?:a\s+)?(?:b\.?sc\.?|bachelor(?:'s)?)\b", combined_text, re.IGNORECASE):
        _add("B.Sc.")
    if re.search(r"\b(?:m\.?sc\.?|master(?:'s)?)\b", type_and_title, re.IGNORECASE):
        _add("MSc")
        if "M.Sc." not in degrees and "B.Sc." not in degrees:
            _add("B.Sc.")
    if re.search(r"\b(?:ph\.?d\.?|doctorate|doctoral)\b", type_and_title, re.IGNORECASE):
        _add("PhD")
    if re.search(r"\binternship|summer\s+school|summer\s+research\b", type_and_title, re.IGNORECASE):
        _add("Internship")
    if re.search(r"\bresearch\s+fellowship\b", type_and_title, re.IGNORECASE):
        _add("Research Fellowship")
    return degrees


def extract_requirements(
    opportunity: dict[str, Any],
    raw_text: str = "",
) -> ExtractedRequirements:
    """Extract normalized deadline, fee, funding, degree, test, citizenship, and document requirements."""
    title = _opp_str(opportunity, "title", "Title", "Program Name", "program_name")
    opp_type = _opp_str(opportunity, "opp_type", "Type", "type")
    funding_field = _opp_str(opportunity, "funding", "Funding", "Funding Type")
    fields_text = _opp_str(opportunity, "fields", "Fields", "Eligibility")
    action_items = _opp_str(opportunity, "action_items", "Action Items", "Required Docs")
    ai_rationale = _opp_str(opportunity, "ai_rationale", "AI Rationale", "Why Fit")
    notes = _opp_str(opportunity, "notes", "Notes")
    body_text = str(raw_text or opportunity.get("raw_text") or "").strip()

    combined = "\n".join(
        part
        for part in (title, opp_type, funding_field, fields_text, action_items, ai_rationale, notes, body_text)
        if part
    )

    deadline_raw = _opp_str(opportunity, "deadline", "Deadline")
    if not deadline_raw and body_text:
        m_dl = _RE_DEADLINE_LINE.search(body_text)
        if m_dl:
            deadline_raw = m_dl.group(1).strip()
    norm_deadline = dates.normalize_deadline(deadline_raw)

    # Application fee extraction
    fee_required = False
    fee_amount = "None specified"
    has_waiver = bool(_RE_FEE_WAIVER.search(combined))
    m_fee = _RE_FEE_AMOUNT_AFTER.search(combined) or _RE_FEE_AMOUNT_BEFORE.search(combined)
    if _RE_NO_FEE.search(combined) and not m_fee:
        fee_required = False
        fee_amount = "None"
    elif m_fee:
        raw_amt = re.sub(r"\s+", " ", m_fee.group(1)).strip()
        usd_est = _parse_fee_usd(raw_amt)
        if usd_est is not None and usd_est <= 0:
            fee_required = False
            fee_amount = "None"
        else:
            fee_required = True
            fee_amount = f"{raw_amt} (waiver available)" if has_waiver else raw_amt
    elif _RE_FEE_GENERIC.search(combined) and not _RE_NO_FEE.search(combined):
        if has_waiver:
            fee_required = True
            fee_amount = "Required (waiver available)"
        else:
            fee_required = True
            fee_amount = "Required (amount unspecified)"
    elif has_waiver:
        fee_required = False
        fee_amount = "Fee waiver available"

    # Funding coverage extraction
    funding_source = f"{funding_field}\n{combined}".strip()
    if _RE_UNFUNDED.search(funding_source):
        funding_type = "Unfunded"
    elif _RE_PARTIAL_FUNDING.search(funding_source) and not _RE_FULL_FUNDING.search(funding_field):
        funding_type = "Partial"
    elif _RE_FULL_FUNDING.search(funding_source) or funding_field.strip().lower() in {"full", "fully funded"}:
        funding_type = "Full"
    elif funding_field.strip().lower() in {"partial", "partial funding"}:
        funding_type = "Partial"
    else:
        funding_type = "Unspecified"

    required_degrees = _extract_degrees(opp_type, title, combined)

    required_tests: list[str] = []
    m_ielts = _RE_IELTS.search(combined)
    if m_ielts and not _is_test_waived_or_optional("IELTS", combined):
        score_str = f" {m_ielts.group(1)}" if m_ielts.group(1) else ""
        required_tests.append(f"IELTS{score_str}")
    m_toefl = _RE_TOEFL.search(combined)
    if m_toefl and not _is_test_waived_or_optional("TOEFL", combined):
        score_str = f" {m_toefl.group(1)}" if m_toefl.group(1) else ""
        required_tests.append(f"TOEFL{score_str}")
    m_gre = _RE_GRE.search(combined)
    if m_gre and not _is_test_waived_or_optional("GRE", combined):
        score_str = f" {m_gre.group(1)}" if m_gre.group(1) else ""
        required_tests.append(f"GRE{score_str}")
    if _RE_DUOLINGO.search(combined) and not _is_test_waived_or_optional("Duolingo", combined):
        required_tests.append("Duolingo")
    if _RE_ENGLISH_PROF.search(combined) and not any(t.startswith(("IELTS", "TOEFL", "Duolingo")) for t in required_tests):
        if not _is_test_waived_or_optional("English proficiency", combined):
            required_tests.append("English Proficiency")

    citizenship_note = ""
    for label, pattern in _RE_CITIZENSHIP_PATTERNS:
        if pattern.search(combined):
            citizenship_note = label
            break

    doc_source = "\n".join(part for part in (action_items, ai_rationale, notes, body_text) if part)
    required_documents: list[str] = []
    for doc_name, pattern in _DOCUMENT_RULES:
        if pattern.search(doc_source):
            if doc_name == "IELTS Certificate" and _is_test_waived_or_optional("IELTS", doc_source):
                continue
            if doc_name == "TOEFL Score Report" and _is_test_waived_or_optional("TOEFL", doc_source):
                continue
            if doc_name == "GRE Score Report" and _is_test_waived_or_optional("GRE", doc_source):
                continue
            required_documents.append(doc_name)

    if not required_documents:
        required_documents = ["CV", "Transcript", "Recommendation Letters", "SOP"]

    return ExtractedRequirements(
        deadline=norm_deadline,
        deadline_raw=deadline_raw,
        fee_amount=fee_amount,
        fee_required=fee_required,
        funding_type=funding_type,
        required_degrees=required_degrees,
        required_documents=required_documents,
        required_tests=required_tests,
        citizenship_note=citizenship_note,
    )


def _is_row_open(row: dict[str, Any], today: dt.date) -> bool:
    archived = row.get("archived")
    archive_done = row.get("archive_done")
    if bool(archived) or bool(archive_done):
        return False
    status_low = str(row.get("status") or "Active").strip().lower()
    if status_low in _CLOSED_STATUSES:
        return False
    norm_deadline = dates.normalize_deadline(row.get("deadline", ""), reference_date=today)
    if norm_deadline == "Closed" or dates.is_deadline_expired(norm_deadline, today=today):
        return False
    return True


def _attach_latest_raw_text(conn: sqlite3.Connection, row_dict: dict[str, Any]) -> dict[str, Any]:
    ckey = str(row_dict.get("canonical_key") or "").strip()
    if not ckey:
        return row_dict
    has_raw = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_documents'"
    ).fetchone()
    if has_raw is None:
        return row_dict
    raw_row = conn.execute(
        "SELECT raw_text FROM raw_documents WHERE canonical_key = ? ORDER BY id DESC LIMIT 1",
        (ckey,),
    ).fetchone()
    if raw_row is not None and raw_row["raw_text"]:
        row_dict["raw_text"] = str(raw_row["raw_text"])
    return row_dict


def load_opportunity_from_store(
    key_or_query: str = "",
    db_path: str | None = None,
    require_open: bool = False,
) -> dict[str, Any]:
    """Read-only SQLite lookup for an opportunity by canonical key, substring, or top open score."""
    target_db = db_path or getattr(config, "DB_FILE", None) or config.PROCESSED_SQLITE_DB
    db_file = Path(target_db)
    if not db_file.exists() or not db_file.is_file():
        raise LookupError(f"Opportunities database not found: {target_db}")

    uri = f"{db_file.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='opportunities'"
        ).fetchone()
        if table_exists is None:
            raise LookupError("Table 'opportunities' does not exist in database")

        query = str(key_or_query or "").strip()
        today = dt.date.today()

        if query:
            exact_row = conn.execute(
                "SELECT * FROM opportunities WHERE canonical_key = ? LIMIT 1",
                (query,),
            ).fetchone()
            if exact_row is not None:
                row_dict = dict(exact_row)
                if not require_open or _is_row_open(row_dict, today):
                    return _attach_latest_raw_text(conn, row_dict)

            like_pat = f"%{query.lower()}%"
            candidates = conn.execute(
                """
                SELECT * FROM opportunities
                WHERE LOWER(title) LIKE ?
                   OR LOWER(canonical_key) LIKE ?
                   OR LOWER(institution) LIKE ?
                ORDER BY COALESCE(match_score, -1) DESC, id ASC
                """,
                (like_pat, like_pat, like_pat),
            ).fetchall()
            for cand in candidates:
                row_dict = dict(cand)
                if not require_open or _is_row_open(row_dict, today):
                    return _attach_latest_raw_text(conn, row_dict)
            raise LookupError(f"No matching opportunity found for query: {query}")

        rows = conn.execute(
            "SELECT * FROM opportunities ORDER BY COALESCE(match_score, -1) DESC, id ASC"
        ).fetchall()
        for row in rows:
            row_dict = dict(row)
            if _is_row_open(row_dict, today):
                return _attach_latest_raw_text(conn, row_dict)
        raise LookupError("No open non-archived opportunities found in store")
    finally:
        conn.close()


def _normalize_doc_token(doc_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", doc_name.lower()).strip()


def _profile_has_document(doc_name: str, profile: ApplicantProfileData) -> bool:
    ready_norm = {_normalize_doc_token(d) for d in profile.ready_documents}
    target_norm = _normalize_doc_token(doc_name)
    if target_norm in ready_norm:
        return True

    aliases: dict[str, set[str]] = {
        "cv": {"cv", "curriculum vitae", "resume"},
        "transcript": {"transcript", "transcripts", "academic transcript", "grade report"},
        "bachelor degree certificate": {"bachelor degree certificate", "bachelor certificate", "bsc certificate", "degree certificate"},
        "master degree certificate": {"master degree certificate", "master certificate", "msc certificate", "msc diploma"},
        "recommendation letters": {"recommendation letters", "recommendation letter", "reference letters", "letters of recommendation", "lor"},
        "sop": {"sop", "statement of purpose", "motivation letter", "personal statement"},
        "research proposal": {"research proposal", "research plan", "research statement"},
        "ielts certificate": {"ielts certificate", "ielts", "ielts score report", "english proficiency certificate"},
        "toefl score report": {"toefl score report", "toefl", "toefl certificate", "english proficiency certificate"},
        "gre score report": {"gre score report", "gre", "gre certificate"},
        "english proficiency certificate": {"english proficiency certificate", "ielts certificate", "toefl score report"},
    }
    accepted = aliases.get(target_norm, {target_norm})
    if ready_norm & accepted:
        return True

    english_held = profile.english_test.strip().lower() not in {"", "none", "n/a", "na"}
    if target_norm in {"ielts certificate", "toefl score report", "english proficiency certificate"} and english_held:
        if "ielts" in target_norm and "ielts" in profile.english_test.lower():
            return True
        if "toefl" in target_norm and "toefl" in profile.english_test.lower():
            return True
        if target_norm == "english proficiency certificate":
            return True

    if target_norm == "gre score report" and profile.gre_score is not None:
        return True

    return False


def _domain_tokens(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z]{2,}", text.lower()))
    return tokens - _GENERIC_FIELD_STOPWORDS


def _evaluate_field_alignment(
    opportunity: dict[str, Any],
    profile: ApplicantProfileData,
    raw_text: str,
) -> tuple[bool, str]:
    opp_fields = _opp_str(opportunity, "fields", "Fields", "Eligibility")
    opp_title = _opp_str(opportunity, "title", "Title")
    opp_context = " ".join(p for p in (opp_fields, opp_title, raw_text) if p).lower()
    if not opp_context.strip():
        return True, "No field restrictions specified"

    profile_phrases = [p.strip().lower() for p in [profile.field, *profile.target_fields] if p.strip()]
    for phrase in profile_phrases:
        if phrase and phrase in opp_context:
            return True, f"Matches target field '{phrase}'"

    profile_tokens = _domain_tokens(" ".join(profile_phrases))
    opp_field_tokens = _domain_tokens(opp_fields or opp_title)
    if not opp_field_tokens:
        return True, "General/multidisciplinary field"

    overlap = profile_tokens & opp_field_tokens
    if overlap:
        return True, f"Overlapping domain keywords: {', '.join(sorted(overlap)[:4])}"
    return False, f"Opportunity focuses on '{opp_fields or opp_title}', outside profile target fields"


def _evaluate_degree_and_level(
    req: ExtractedRequirements,
    opportunity: dict[str, Any],
    profile: ApplicantProfileData,
    raw_text: str,
) -> tuple[list[ChecklistItem], list[GapItem]]:
    items: list[ChecklistItem] = []
    gaps: list[GapItem] = []

    held_low = profile.degree_held.strip().lower()
    has_bsc = any(tok in held_low for tok in ("b.sc", "bsc", "bachelor", "m.sc", "msc", "master", "phd", "doctor"))
    has_msc = any(tok in held_low for tok in ("m.sc", "msc", "master", "phd", "doctor"))
    has_phd = any(tok in held_low for tok in ("phd", "ph.d", "doctor"))

    target_low = {t.strip().lower() for t in profile.target_degrees}
    opp_type = _opp_str(opportunity, "opp_type", "Type", "type")
    opp_title = _opp_str(opportunity, "title", "Title")
    req_set = {d.lower() for d in req.required_degrees}
    combined = f"{opp_type} {opp_title} {raw_text}".lower()

    is_postdoc = "postdoc" in req_set or "postdoc" in combined
    is_direct_phd = "direct phd" in req_set or "direct phd" in combined
    is_phd = ("phd" in req_set or re.search(r"\bph\.?d\b|\bdoctoral\b", f"{opp_type} {opp_title}".lower()) is not None) and not is_postdoc
    is_msc_prog = "msc" in req_set or re.search(r"\bm\.?sc\b|\bmaster", f"{opp_type} {opp_title}".lower()) is not None
    requires_msc_prereq = "m.sc." in req_set or bool(
        re.search(r"\b(?:m\.?sc\.?|master(?:'s)?)\s+(?:degree\s+)?(?:required|mandatory|prerequisite)\b", combined)
    )
    accepts_bsc = "b.sc." in req_set or is_direct_phd or bool(
        re.search(r"\b(?:b\.?sc\.?|bachelor(?:'s)?)\s+(?:degree\s+)?(?:accepted|eligible|entry|to\s+phd)\b", combined)
    )
    allow_phd_without_msc = bool(profile.constraints.get("allow_phd_only_without_msc", False))

    degree_status: Literal["ready", "missing", "verify", "optional"] = "ready"
    degree_note = f"Holds {profile.degree_held or 'Unspecified'}"

    if is_postdoc and not has_phd:
        degree_status = "missing"
        gaps.append(
            GapItem(
                code="DEGREE_POSTDOC_PHD_REQUIRED",
                severity="blocker",
                title="PhD required for Postdoctoral role",
                detail=f"Applicant holds {profile.degree_held or 'none'}, whereas Postdoctoral positions require a PhD.",
            )
        )
    elif requires_msc_prereq and not has_msc:
        degree_status = "missing"
        gaps.append(
            GapItem(
                code="DEGREE_MSC_REQUIRED",
                severity="blocker",
                title="Master's degree prerequisite not met",
                detail=f"Opportunity requires an M.Sc./Master's degree; applicant holds {profile.degree_held or 'B.Sc.'}.",
            )
        )
    elif is_phd and not has_msc and not accepts_bsc:
        if not allow_phd_without_msc:
            degree_status = "missing"
            gaps.append(
                GapItem(
                    code="PHD_ONLY_WITHOUT_MSC_DISALLOWED",
                    severity="blocker",
                    title="PhD-only program without confirmed direct B.Sc. entry",
                    detail=(
                        f"Profile constraint allow_phd_only_without_msc=False and applicant holds {profile.degree_held}; "
                        "opportunity is PhD-level without explicit B.Sc./Direct PhD entry."
                    ),
                )
            )
        else:
            degree_status = "verify"
            gaps.append(
                GapItem(
                    code="DEGREE_VERIFY_DIRECT_PHD",
                    severity="warning",
                    title="Verify B.Sc.-to-PhD entry",
                    detail="Program is PhD-level; confirm whether B.Sc. entry is permitted.",
                )
            )
    elif is_msc_prog and not has_bsc:
        degree_status = "missing"
        gaps.append(
            GapItem(
                code="DEGREE_BSC_REQUIRED",
                severity="blocker",
                title="Bachelor's degree required",
                detail=f"MSc program requires a B.Sc. degree; applicant holds {profile.degree_held or 'none'}.",
            )
        )

    # Check alignment with profile.target_degrees
    program_levels: set[str] = set()
    if is_msc_prog:
        program_levels.add("msc")
    if is_direct_phd:
        program_levels.update({"direct phd", "phd"})
    elif is_phd:
        program_levels.add("phd")
    if is_postdoc:
        program_levels.add("postdoc")
    if "internship" in req_set:
        program_levels.add("internship")
    if "research fellowship" in req_set:
        program_levels.add("research fellowship")

    if program_levels and target_low and not (program_levels & target_low):
        gaps.append(
            GapItem(
                code="TARGET_DEGREE_MISMATCH",
                severity="warning",
                title="Program level outside profile target_degrees",
                detail=(
                    f"Opportunity targets {', '.join(sorted(program_levels))}, while profile targets "
                    f"{', '.join(profile.target_degrees)}."
                ),
            )
        )
        if degree_status == "ready":
            degree_status = "verify"
            degree_note = f"Eligible by degree held ({profile.degree_held}), but outside target_degrees"

    items.append(
        ChecklistItem(
            key="degree_eligibility",
            label="Degree & Academic Level Eligibility",
            category="eligibility",
            required=True,
            status=degree_status,
            note=degree_note,
        )
    )
    return items, gaps


_RE_NON_EU_CIT = re.compile(r"\bnon[-\s]?eu\b", re.IGNORECASE)
_RE_EU_CIT = re.compile(r"\b(?:eu|eea|european\s+union)\b", re.IGNORECASE)
_RE_US_CIT = re.compile(r"\b(?:u\.?s\.?a?|united\s+states|american)\b", re.IGNORECASE)
_RE_UK_CIT = re.compile(r"\b(?:u\.?k\.?|united\s+kingdom|british)\b", re.IGNORECASE)


def _is_eu_citizen(cit_low: str) -> bool:
    if _RE_NON_EU_CIT.search(cit_low):
        return False
    return bool(_RE_EU_CIT.search(cit_low))


def _is_us_citizen(cit_low: str) -> bool:
    return bool(_RE_US_CIT.search(cit_low))


def _is_uk_citizen(cit_low: str) -> bool:
    return bool(_RE_UK_CIT.search(cit_low))


def _evaluate_citizenship(req: ExtractedRequirements, profile: ApplicantProfileData) -> tuple[ChecklistItem, list[GapItem]]:
    note = req.citizenship_note.strip()
    cit_low = profile.citizenship.strip().lower()
    gaps: list[GapItem] = []

    if not note or "all nationalities" in note.lower():
        return (
            ChecklistItem(
                key="citizenship_eligibility",
                label="Citizenship / Nationality Eligibility",
                category="eligibility",
                required=True,
                status="ready",
                note=note or f"No restriction noted ({profile.citizenship or 'Unspecified'})",
            ),
            gaps,
        )

    note_low = note.lower()
    if "eu/eea" in note_low and not _is_eu_citizen(cit_low):
        gaps.append(
            GapItem(
                code="CITIZENSHIP_EU_ONLY",
                severity="blocker",
                title="EU/EEA citizenship restriction",
                detail=f"Opportunity states '{note}', which conflicts with profile citizenship '{profile.citizenship}'.",
            )
        )
        return (
            ChecklistItem(
                key="citizenship_eligibility",
                label="Citizenship / Nationality Eligibility",
                category="eligibility",
                required=True,
                status="missing",
                note=note,
            ),
            gaps,
        )

    if ("us citizens" in note_low and not _is_us_citizen(cit_low)) or (
        "uk/home" in note_low and not _is_uk_citizen(cit_low)
    ):
        gaps.append(
            GapItem(
                code="CITIZENSHIP_DOMESTIC_ONLY",
                severity="blocker",
                title="Domestic citizenship restriction",
                detail=f"Opportunity states '{note}', which conflicts with profile citizenship '{profile.citizenship}'.",
            )
        )
        return (
            ChecklistItem(
                key="citizenship_eligibility",
                label="Citizenship / Nationality Eligibility",
                category="eligibility",
                required=True,
                status="missing",
                note=note,
            ),
            gaps,
        )

    if "non-eu" in note_low and _is_eu_citizen(cit_low) and "international" not in cit_low:
        gaps.append(
            GapItem(
                code="CITIZENSHIP_NON_EU_ONLY",
                severity="warning",
                title="Non-EU restriction may apply",
                detail=f"Opportunity mentions '{note}'; confirm eligibility for '{profile.citizenship}'.",
            )
        )
        return (
            ChecklistItem(
                key="citizenship_eligibility",
                label="Citizenship / Nationality Eligibility",
                category="eligibility",
                required=True,
                status="verify",
                note=note,
            ),
            gaps,
        )

    return (
        ChecklistItem(
            key="citizenship_eligibility",
            label="Citizenship / Nationality Eligibility",
            category="eligibility",
            required=True,
            status="verify",
            note=f"{note} (verify against {profile.citizenship or 'applicant citizenship'})",
        ),
        gaps,
    )


def build_application_checklist(
    opportunity: dict[str, Any],
    profile: ApplicantProfileData,
    raw_text: str = "",
) -> ApplicationChecklist:
    """Evaluate all extracted opportunity requirements against an applicant profile."""
    effective_raw = raw_text or str(opportunity.get("raw_text") or "")
    req = extract_requirements(opportunity, raw_text=effective_raw)

    canonical_key = _opp_str(opportunity, "canonical_key") or "unknown"
    title = _opp_str(opportunity, "title", "Title", "Program Name") or "Untitled Opportunity"
    institution = _opp_str(opportunity, "institution", "Institution/Country", "Institution")
    link = _opp_str(opportunity, "link", "Link", "source_url")

    items: list[ChecklistItem] = []
    gaps: list[GapItem] = []

    # 1. Deadline check
    if req.deadline == "Closed" or dates.is_deadline_expired(req.deadline):
        items.append(
            ChecklistItem(
                key="deadline_status",
                label="Application Deadline Open",
                category="timeline",
                required=True,
                status="missing",
                note=f"Closed/Expired ({req.deadline_raw or req.deadline})",
            )
        )
        gaps.append(
            GapItem(
                code="DEADLINE_CLOSED",
                severity="blocker",
                title="Application deadline has closed",
                detail=f"Deadline '{req.deadline_raw or req.deadline}' is closed or in the past.",
            )
        )
    elif req.deadline == "Unspecified":
        items.append(
            ChecklistItem(
                key="deadline_status",
                label="Confirm Application Deadline",
                category="timeline",
                required=True,
                status="verify",
                note="Deadline unspecified; verify on official portal",
            )
        )
        gaps.append(
            GapItem(
                code="DEADLINE_UNSPECIFIED",
                severity="warning",
                title="Deadline unspecified",
                detail="Verify exact closing date on the official program page.",
            )
        )
    else:
        items.append(
            ChecklistItem(
                key="deadline_status",
                label="Application Deadline Open",
                category="timeline",
                required=True,
                status="ready",
                note=req.deadline,
            )
        )

    # 2. Degree & academic level check
    deg_items, deg_gaps = _evaluate_degree_and_level(req, opportunity, profile, effective_raw)
    items.extend(deg_items)
    gaps.extend(deg_gaps)

    # 3. Field alignment check
    field_ok, field_note = _evaluate_field_alignment(opportunity, profile, effective_raw)
    items.append(
        ChecklistItem(
            key="field_alignment",
            label="Research Field Alignment",
            category="eligibility",
            required=True,
            status="ready" if field_ok else "verify",
            note=field_note,
        )
    )
    if not field_ok:
        gaps.append(
            GapItem(
                code="FIELD_MISMATCH",
                severity="warning",
                title="Potential research field mismatch",
                detail=field_note,
            )
        )

    # 4. Citizenship check
    cit_item, cit_gaps = _evaluate_citizenship(req, profile)
    items.append(cit_item)
    gaps.extend(cit_gaps)

    # 5. Funding requirement check
    require_full = (
        profile.funding_requirement.strip().lower() == "full"
        or bool(profile.constraints.get("require_full_funding", False))
    )
    if require_full and req.funding_type in {"Partial", "Unfunded"}:
        items.append(
            ChecklistItem(
                key="funding_coverage",
                label="Full Funding Coverage",
                category="funding",
                required=True,
                status="missing",
                note=f"Opportunity funding: {req.funding_type}",
            )
        )
        gaps.append(
            GapItem(
                code="FUNDING_INSUFFICIENT",
                severity="blocker",
                title="Full funding requirement not met",
                detail=f"Profile requires full funding, whereas opportunity offers {req.funding_type} funding.",
            )
        )
    elif require_full and req.funding_type == "Unspecified":
        items.append(
            ChecklistItem(
                key="funding_coverage",
                label="Confirm Full Funding Coverage",
                category="funding",
                required=True,
                status="verify",
                note="Funding level unspecified; verify tuition + stipend coverage",
            )
        )
        gaps.append(
            GapItem(
                code="FUNDING_UNSPECIFIED",
                severity="warning",
                title="Funding coverage unconfirmed",
                detail="Profile requires full funding; confirm full scholarship/stipend terms on portal.",
            )
        )
    else:
        items.append(
            ChecklistItem(
                key="funding_coverage",
                label="Funding Coverage",
                category="funding",
                required=True,
                status="ready",
                note=f"Funding: {req.funding_type}",
            )
        )

    # 6. Application fee check
    max_fee_usd = profile.constraints.get("max_application_fee_usd")
    if max_fee_usd is not None:
        max_fee_val = float(max_fee_usd)
        fee_usd = _parse_fee_usd(req.fee_amount) if req.fee_required else 0.0
        if req.fee_required and fee_usd is not None and fee_usd > max_fee_val:
            items.append(
                ChecklistItem(
                    key="application_fee",
                    label="Application Fee Budget",
                    category="funding",
                    required=True,
                    status="missing",
                    note=f"Fee {req.fee_amount} exceeds max ${max_fee_val:.0f}",
                )
            )
            gaps.append(
                GapItem(
                    code="FEE_EXCEEDS_LIMIT",
                    severity="blocker",
                    title="Application fee exceeds profile limit",
                    detail=f"Extracted fee '{req.fee_amount}' (~${fee_usd:.2f}) exceeds profile max_application_fee_usd=${max_fee_val:.0f}.",
                )
            )
        elif req.fee_required and fee_usd is None and max_fee_val <= 0:
            items.append(
                ChecklistItem(
                    key="application_fee",
                    label="Verify Application Fee Waiver",
                    category="funding",
                    required=True,
                    status="verify",
                    note=f"{req.fee_amount}; profile limit is $0",
                )
            )
            gaps.append(
                GapItem(
                    code="FEE_VERIFY_WAIVER",
                    severity="warning",
                    title="Verify application fee or waiver",
                    detail=f"Fee status '{req.fee_amount}' needs verification against $0 fee limit.",
                )
            )
        else:
            items.append(
                ChecklistItem(
                    key="application_fee",
                    label="Application Fee Budget",
                    category="funding",
                    required=False if not req.fee_required else True,
                    status="ready" if not req.fee_required else "ready",
                    note=req.fee_amount,
                )
            )
    else:
        items.append(
            ChecklistItem(
                key="application_fee",
                label="Application Fee",
                category="funding",
                required=req.fee_required,
                status="verify" if req.fee_required else "ready",
                note=req.fee_amount,
            )
        )

    # 7. Standardized tests check
    english_held_raw = profile.english_test.strip()
    has_english_test = english_held_raw.lower() not in {"", "none", "n/a", "na"}
    for test_req in req.required_tests:
        test_low = test_req.lower()
        if test_low.startswith(("ielts", "toefl", "duolingo", "english")):
            if has_english_test:
                items.append(
                    ChecklistItem(
                        key=f"test_{re.sub(r'[^a-z0-9]+', '_', test_low)}",
                        label=f"Test Requirement: {test_req}",
                        category="tests",
                        required=True,
                        status="ready",
                        note=f"Profile holds {english_held_raw}",
                    )
                )
            else:
                items.append(
                    ChecklistItem(
                        key=f"test_{re.sub(r'[^a-z0-9]+', '_', test_low)}",
                        label=f"Test Requirement: {test_req}",
                        category="tests",
                        required=True,
                        status="missing",
                        note="No English test score on profile",
                    )
                )
                gaps.append(
                    GapItem(
                        code="MISSING_ENGLISH_TEST",
                        severity="warning",
                        title=f"Missing required English test ({test_req})",
                        detail=f"Opportunity lists {test_req}, while profile english_test is '{english_held_raw or 'None'}'.",
                    )
                )
        elif test_low.startswith("gre"):
            if profile.gre_score is not None:
                items.append(
                    ChecklistItem(
                        key="test_gre",
                        label=f"Test Requirement: {test_req}",
                        category="tests",
                        required=True,
                        status="ready",
                        note=f"Profile GRE score: {profile.gre_score}",
                    )
                )
            else:
                items.append(
                    ChecklistItem(
                        key="test_gre",
                        label=f"Test Requirement: {test_req}",
                        category="tests",
                        required=True,
                        status="missing",
                        note="No GRE score on profile",
                    )
                )
                gaps.append(
                    GapItem(
                        code="MISSING_GRE_TEST",
                        severity="warning",
                        title=f"Missing required GRE score ({test_req})",
                        detail="Opportunity mentions GRE requirement, while profile gre_score is unset.",
                    )
                )

    # 8. Required documents check
    for doc in req.required_documents:
        doc_key = f"doc_{re.sub(r'[^a-z0-9]+', '_', doc.lower()).strip('_')}"
        has_doc = _profile_has_document(doc, profile)
        items.append(
            ChecklistItem(
                key=doc_key,
                label=f"Document: {doc}",
                category="documents",
                required=True,
                status="ready" if has_doc else "missing",
                note="Present in profile ready_documents" if has_doc else "Not in profile ready_documents",
            )
        )
        if not has_doc:
            gaps.append(
                GapItem(
                    code=f"MISSING_DOC_{re.sub(r'[^A-Z0-9]+', '_', doc.upper()).strip('_')}",
                    severity="warning",
                    title=f"Missing document: {doc}",
                    detail=f"Prepare '{doc}' before submission (missing from profile '{profile.id}').",
                )
            )

    eligible = not any(g.severity == "blocker" for g in gaps)

    # Deterministic readiness score (0-100)
    req_items = [it for it in items if it.required]
    if req_items:
        points = 0.0
        for it in req_items:
            if it.status == "ready":
                points += 1.0
            elif it.status == "verify":
                points += 0.5
        base_score = 100.0 * (points / len(req_items))
    else:
        base_score = 100.0

    blocker_count = sum(1 for g in gaps if g.severity == "blocker")
    warning_count = sum(1 for g in gaps if g.severity == "warning")
    adjusted = base_score - (blocker_count * 20.0) - (warning_count * 3.0)
    readiness_score = max(0, min(100, int(round(adjusted))))

    # Actionable next steps
    next_steps: list[str] = []
    for gap in gaps:
        if gap.severity == "blocker":
            next_steps.append(f"[Blocker] Resolve or skip: {gap.title} — {gap.detail}")
    for item in items:
        if item.status == "missing" and item.category in {"tests", "documents"}:
            next_steps.append(f"Prepare {item.label}: {item.note}")
        elif item.status == "verify":
            next_steps.append(f"Verify {item.label}: {item.note}")
    if eligible and req.deadline not in {"Closed", "Unspecified"}:
        next_steps.append(f"Submit complete application package before {req.deadline}")
    elif not next_steps:
        next_steps.append("All extracted requirements are satisfied; proceed to portal review.")

    return ApplicationChecklist(
        canonical_key=canonical_key,
        title=title,
        institution=institution,
        link=link,
        profile_id=profile.id,
        requirements=req,
        items=items,
        gaps=gaps,
        readiness_score=readiness_score,
        eligible=eligible,
        next_steps=next_steps,
    )


def render_checklist_markdown(checklist: ApplicationChecklist) -> str:
    """Render an ApplicationChecklist as a structured human-readable Markdown report."""
    req = checklist.requirements
    eligibility_label = "ELIGIBLE" if checklist.eligible else "NOT ELIGIBLE"
    lines: list[str] = [
        f"# Application Checklist: {checklist.title}",
        "",
        f"- **Profile:** `{checklist.profile_id}`",
        f"- **Canonical Key:** `{checklist.canonical_key}`",
        f"- **Institution:** {checklist.institution or 'Unspecified'}",
        f"- **Link:** {checklist.link or 'Unspecified'}",
        f"- **Eligibility:** **{eligibility_label}**",
        f"- **Readiness Score:** **{checklist.readiness_score}/100**",
        "",
        "## Extracted Requirements",
        f"- **Deadline:** `{req.deadline}` (raw: `{req.deadline_raw or 'N/A'}`)",
        f"- **Application Fee:** {req.fee_amount} (required: `{req.fee_required}`)",
        f"- **Funding Coverage:** {req.funding_type}",
        f"- **Required Degrees:** {', '.join(req.required_degrees) or 'Unspecified'}",
        f"- **Required Tests:** {', '.join(req.required_tests) or 'None specified'}",
        f"- **Citizenship Note:** {req.citizenship_note or 'Unspecified'}",
        f"- **Required Documents:** {', '.join(req.required_documents) or 'None specified'}",
        "",
        "## Checklist Items",
    ]
    for item in checklist.items:
        tag = item.status.upper()
        req_tag = "required" if item.required else "optional"
        note_part = f" — {item.note}" if item.note else ""
        lines.append(f"- [{tag}] **{item.label}** ({item.category}, {req_tag}){note_part}")

    lines.extend(["", "## Gaps & Risks"])
    if not checklist.gaps:
        lines.append("- None detected.")
    else:
        for gap in checklist.gaps:
            lines.append(f"- **[{gap.severity.upper()}] {gap.title}** (`{gap.code}`): {gap.detail}")

    lines.extend(["", "## Next Steps"])
    for idx, step in enumerate(checklist.next_steps, start=1):
        lines.append(f"{idx}. {step}")

    return "\n".join(lines)


def _escape_ics_text(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def _fold_ics_line(line: str) -> str:
    """Fold a single RFC 5545 content line at 75 UTF-8 octets using CRLF + SPACE."""
    encoded = line.encode("utf-8")
    if len(encoded) <= 75:
        return line
    chunks: list[str] = []
    current = ""
    limit = 75
    for ch in line:
        ch_bytes = ch.encode("utf-8")
        if len(current.encode("utf-8")) + len(ch_bytes) > limit:
            chunks.append(current)
            current = " " + ch
            limit = 75
        else:
            current += ch
    if current:
        chunks.append(current)
    return "\r\n".join(chunks)


def _extract_calendar_fields(item: dict[str, Any] | ApplicationChecklist) -> dict[str, str]:
    if isinstance(item, ApplicationChecklist):
        return {
            "canonical_key": item.canonical_key,
            "title": item.title,
            "institution": item.institution,
            "link": item.link,
            "deadline": item.requirements.deadline,
            "funding": item.requirements.funding_type,
        }
    return {
        "canonical_key": _opp_str(item, "canonical_key"),
        "title": _opp_str(item, "title", "Title", "Program Name") or "Scholarship Deadline",
        "institution": _opp_str(item, "institution", "Institution/Country", "Institution"),
        "link": _opp_str(item, "link", "Link", "source_url"),
        "deadline": _opp_str(item, "deadline", "Deadline"),
        "funding": _opp_str(item, "funding", "Funding", "Funding Type"),
    }


def export_ics_calendar(
    items: Sequence[dict[str, Any] | ApplicationChecklist],
    output_path: str | Path | None = None,
    reminder_days: tuple[int, ...] = (14, 7, 1),
    calendar_name: str = "ScholarshipsHunter Deadlines",
) -> dict[str, Any]:
    """Generate an RFC 5545 VCALENDAR with VEVENT + VALARM blocks for dated deadlines."""
    dtstamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ScholarshipsHunter//Phase4//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape_ics_text(calendar_name)}",
    ]

    events_written = 0
    skipped = 0

    for item in items:
        fields = _extract_calendar_fields(item)
        norm_deadline = dates.normalize_deadline(fields["deadline"])
        if not _RE_ISO_DATE.match(norm_deadline):
            skipped += 1
            continue
        try:
            deadline_date = dt.date.fromisoformat(norm_deadline)
        except ValueError:
            skipped += 1
            continue

        end_date = deadline_date + dt.timedelta(days=1)
        uid_seed = f"{fields['canonical_key']}|{fields['title']}|{fields['link']}|{norm_deadline}"
        uid = f"{hashlib.sha256(uid_seed.encode('utf-8')).hexdigest()[:24]}@scholarshipshunter.local"

        desc_parts = []
        if fields["institution"]:
            desc_parts.append(f"Institution: {fields['institution']}")
        if fields["funding"]:
            desc_parts.append(f"Funding: {fields['funding']}")
        if fields["link"]:
            desc_parts.append(f"Portal: {fields['link']}")
        desc_parts.append(f"Deadline: {norm_deadline}")
        description = "\n".join(desc_parts)

        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART;VALUE=DATE:{deadline_date:%Y%m%d}",
                f"DTEND;VALUE=DATE:{end_date:%Y%m%d}",
                f"SUMMARY:{_escape_ics_text('Deadline: ' + fields['title'])}",
                f"DESCRIPTION:{_escape_ics_text(description)}",
            ]
        )
        if fields["link"]:
            clean_link = re.split(r"[\r\n]+", fields["link"], maxsplit=1)[0].strip()
            if re.match(r"^https?://\S+$", clean_link, re.IGNORECASE):
                lines.append(f"URL:{clean_link}")

        for days in reminder_days:
            if int(days) < 0:
                continue
            d_int = int(days)
            alarm_desc = f"Reminder: {fields['title']} deadline in {d_int} day(s)"
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    f"DESCRIPTION:{_escape_ics_text(alarm_desc)}",
                    f"TRIGGER:-P{d_int}D",
                    "END:VALARM",
                ]
            )

        lines.append("END:VEVENT")
        events_written += 1

    lines.append("END:VCALENDAR")
    folded_lines = [_fold_ics_line(line) for line in lines]
    ics_text = "\r\n".join(folded_lines) + "\r\n"

    resolved_out: str | None = None
    if output_path is not None:
        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = out_file.with_name(f".{out_file.name}.tmp.{os.getpid()}")
        try:
            with open(tmp_file, "w", encoding="utf-8", newline="") as handle:
                handle.write(ics_text)
            os.replace(tmp_file, out_file)
        finally:
            if tmp_file.exists():
                try:
                    tmp_file.unlink()
                except OSError:
                    pass
        resolved_out = str(out_file)

    return {
        "ics_text": ics_text,
        "events_written": events_written,
        "skipped": skipped,
        "output_path": resolved_out,
    }
