"""Paper / SOP review assistant with YAML rubrics, verified evidence spans, and claim checks."""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import Any, Callable

import yaml
from pydantic import BaseModel, Field

from src.core import dates

# ---------------------------------------------------------------------------
# Pydantic v2 models
# ---------------------------------------------------------------------------


class RubricCriterion(BaseModel):
    id: str
    name: str
    weight: float = 1.0
    description: str = ""
    positive_signals: list[str] = Field(default_factory=list)
    required_evidence: bool = True


class ReviewRubric(BaseModel):
    id: str
    name: str
    version: str = "1.0"
    description: str = ""
    criteria: list[RubricCriterion] = Field(default_factory=list)


class EvidenceSpan(BaseModel):
    criterion_id: str
    quote: str
    start_char: int
    end_char: int
    verified_in_document: bool


class UnsupportedClaimFlag(BaseModel):
    category: str
    severity: str
    claim_quote: str
    opportunity_quote: str
    explanation: str


class CriterionEvaluation(BaseModel):
    criterion_id: str
    criterion_name: str
    score: float
    weight: float
    matched_signals: list[str] = Field(default_factory=list)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    feedback: str = ""


class ReviewReport(BaseModel):
    rubric_id: str
    rubric_name: str
    overall_score: float
    criteria_results: list[CriterionEvaluation] = Field(default_factory=list)
    unsupported_claims: list[UnsupportedClaimFlag] = Field(default_factory=list)
    summary: str = ""


# ---------------------------------------------------------------------------
# Rubric discovery & loading
# ---------------------------------------------------------------------------


def default_rubrics_dir() -> Path:
    """Return the built-in rubrics directory."""
    return Path(__file__).resolve().parent / "rubrics"


def list_rubrics(rubrics_dir: str | Path | None = None) -> list[str]:
    """List available rubric names in ``rubrics_dir`` (sorted)."""
    target_dir = Path(rubrics_dir) if rubrics_dir is not None else default_rubrics_dir()
    if not target_dir.exists() or not target_dir.is_dir():
        return []
    names = {
        path.stem
        for path in target_dir.iterdir()
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}
    }
    return sorted(names)


def load_rubric(
    rubric: str | Path = "sop_review",
    rubrics_dir: str | Path | None = None,
) -> ReviewRubric:
    """Load a rubric by name (e.g. ``'sop_review'``) or explicit YAML file path."""
    candidate = Path(rubric)
    if candidate.is_file():
        path = candidate
    elif isinstance(rubric, Path) or candidate.suffix.lower() in {".yaml", ".yml"} or "/" in str(rubric) or "\\" in str(rubric):
        if candidate.exists():
            path = candidate
        else:
            base = Path(rubrics_dir) if rubrics_dir is not None else default_rubrics_dir()
            alt = base / candidate.name
            path = alt if alt.is_file() else candidate
    else:
        base = Path(rubrics_dir) if rubrics_dir is not None else default_rubrics_dir()
        yaml_path = base / f"{rubric}.yaml"
        yml_path = base / f"{rubric}.yml"
        path = yaml_path if yaml_path.is_file() else yml_path

    if not path.is_file():
        raise FileNotFoundError(f"Rubric file not found: {path}")

    raw_data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        raise ValueError(f"Invalid rubric YAML structure in {path}")
    return ReviewRubric.model_validate(raw_data)


# ---------------------------------------------------------------------------
# Exact-offset sentence segmentation & evidence extraction
# ---------------------------------------------------------------------------

_NON_BOUNDARY_ABBREVS = (
    "b.sc",
    "m.sc",
    "ph.d",
    "b.a",
    "m.a",
    "b.eng",
    "m.eng",
    "e.g",
    "i.e",
    "et al",
    "dr",
    "prof",
    "mr",
    "ms",
    "mrs",
    "u.s",
    "u.k",
    "vs",
    "fig",
    "eq",
    "no",
    "ref",
    "vol",
    "approx",
)


def _is_non_boundary_period(text: str, dot_idx: int) -> bool:
    """Return True when the period at ``dot_idx`` is part of a decimal, initial, or abbreviation."""
    if dot_idx > 0 and dot_idx + 1 < len(text) and text[dot_idx - 1].isdigit() and text[dot_idx + 1].isdigit():
        return True

    prefix = text[max(0, dot_idx - 12) : dot_idx].lower()
    for abbr in _NON_BOUNDARY_ABBREVS:
        if prefix.endswith(abbr):
            before_idx = len(prefix) - len(abbr) - 1
            if before_idx < 0 or not prefix[before_idx].isalnum():
                # Abbreviations like B.Sc. or M.Sc. still end a sentence if followed by a new sentence starter?
                # Wait: treat known title/inline abbreviations as non-splitting if followed by lowercase/punctuation,
                # and treat title/figure/initial prefixes as non-splitting always.
                if abbr in {"dr", "prof", "mr", "ms", "mrs", "fig", "eq", "no", "ref", "vol", "e.g", "i.e", "et al", "vs", "approx"}:
                    return True
                after = text[dot_idx + 1 :].lstrip()
                if after and (after[0].islower() or after[0] in {",", ";", ":", ")", "]"}):
                    return True

    # Single-letter initials like "A. Smith"
    if dot_idx >= 1 and text[dot_idx - 1].isalpha():
        if dot_idx == 1 or not text[dot_idx - 2].isalnum():
            if text[dot_idx - 1].isupper():
                return True

    return False


def _split_sentences_with_offsets(text: str) -> list[tuple[str, int, int]]:
    """Split ``text`` into verbatim ``(sentence, start_char, end_char)`` tuples."""
    if not text:
        return []

    spans: list[tuple[str, int, int]] = []
    n = len(text)
    seg_start = 0
    i = 0

    def _emit(raw_start: int, raw_end: int) -> None:
        s, e = raw_start, raw_end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append((text[s:e], s, e))

    while i < n:
        ch = text[i]
        if ch == "\n":
            _emit(seg_start, i)
            i += 1
            seg_start = i
            continue

        if ch in ".!?":
            end_punct = i + 1
            while end_punct < n and text[end_punct] in ".!?":
                end_punct += 1
            if ch == "." and end_punct == i + 1 and _is_non_boundary_period(text, i):
                i = end_punct
                continue

            trail = end_punct
            while trail < n and text[trail] in "\"')]}":
                trail += 1
            if trail == n or text[trail].isspace():
                _emit(seg_start, trail)
                i = trail
                seg_start = i
                continue
            i = end_punct
            continue

        i += 1

    if seg_start < n:
        _emit(seg_start, n)

    return spans


def _compile_signal_pattern(signal: str) -> re.Pattern[str]:
    escaped = re.escape(signal.strip())
    return re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)


def _match_signals_in_text(text: str, signals: list[str]) -> list[str]:
    matched: list[str] = []
    for sig in signals:
        s = sig.strip()
        if not s:
            continue
        if _compile_signal_pattern(s).search(text):
            matched.append(s)
    return matched


def extract_evidence_spans(
    document_text: str,
    criterion: RubricCriterion,
    max_spans: int = 2,
) -> list[EvidenceSpan]:
    """Extract up to ``max_spans`` verified verbatim evidence spans for ``criterion``."""
    if not document_text or max_spans <= 0:
        return []

    sentences = _split_sentences_with_offsets(document_text)
    if not sentences:
        return []

    patterns = [(sig, _compile_signal_pattern(sig)) for sig in criterion.positive_signals if sig.strip()]
    fallback_terms = [
        w
        for w in re.findall(r"[A-Za-z]{4,}", f"{criterion.name} {criterion.description}")
        if w.lower() not in {"with", "from", "that", "this", "their", "clear", "clearly", "such", "than", "rather"}
    ]
    fallback_patterns = [_compile_signal_pattern(term) for term in dict.fromkeys(fallback_terms)]

    scored: list[tuple[float, int, str, int, int]] = []
    for sent, start, end in sentences:
        sig_hits = 0
        phrase_bonus = 0.0
        for sig, pat in patterns:
            if pat.search(sent):
                sig_hits += 1
                if " " in sig or "-" in sig:
                    phrase_bonus += 0.5

        fallback_hits = sum(1 for pat in fallback_patterns if pat.search(sent)) if sig_hits == 0 else 0
        total_score = sig_hits * 2.0 + phrase_bonus + fallback_hits * 0.4
        if total_score > 0:
            scored.append((total_score, -start, sent, start, end))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

    results: list[EvidenceSpan] = []
    for _, _, sent, start, end in scored[:max_spans]:
        if document_text[start:end] == sent:
            results.append(
                EvidenceSpan(
                    criterion_id=criterion.id,
                    quote=sent,
                    start_char=start,
                    end_char=end,
                    verified_in_document=True,
                )
            )
    return results


# ---------------------------------------------------------------------------
# Unsupported-claim & contradiction detection
# ---------------------------------------------------------------------------

# 1. Funding patterns
_DOC_FULL_FUNDING_RE = re.compile(
    r"\b(?<!not\s)(?:full(?:y)?[\s-]+fund(?:ed|ing)|100%\s+fund(?:ed|ing)|full\s+(?:tuition\s+and\s+)?stipend|full\s+scholarship|all[\s-]+expenses[\s-]+paid)\b",
    re.IGNORECASE,
)
_DOC_STIPEND_RE = re.compile(
    r"\b(?<!no\s)(?:monthly\s+(?:living\s+)?stipend|living\s+stipend|generous\s+stipend|(?:includes?|provides?)\s+(?:a\s+)?(?:monthly\s+)?stipend|stipend\s+of)\b",
    re.IGNORECASE,
)
_DOC_TRAVEL_RE = re.compile(
    r"\b(?:(?:(?:full|international|round[-\s]?trip|return)\s+){0,2}"
    r"(?:airfare|travel(?:\s+(?:costs?|expenses?))?|flights?(?:\s+tickets?)?)\s+(?:(?:are|is)\s+)?(?<!\bnot\s)covered"
    r"|(?<!\bnot\s)(?:covers?|includes?|provides?)\s+(?:(?:full|international|round[-\s]?trip|return)\s+){0,2}"
    r"(?:airfare|travel(?:\s+(?:costs?|expenses?|allowance|support))?|flights?(?:\s+tickets?)?))\b",
    re.IGNORECASE,
)

_OPP_NO_FUNDING_RE = re.compile(
    r"\b(?:self[\s-]+funded|unfunded|no\s+funding|does\s+not\s+provide\s+funding|partial(?:ly)?[\s-]+fund(?:ed|ing)|tuition[\s-]+waiver[\s-]+only|tuition[\s-]+only|only\s+covers?\s+tuition|covers?\s+tuition\s+only|fee\s+waiver\s+only)\b",
    re.IGNORECASE,
)
_OPP_NO_STIPEND_RE = re.compile(
    r"\b(?:no\s+(?:monthly\s+)?stipend|does\s+not\s+(?:include|offer|provide)\s+(?:a\s+)?(?:living\s+)?stipend|without\s+(?:a\s+)?stipend|living\s+(?:costs?|expenses?)\s+(?:are\s+)?not\s+covered)\b",
    re.IGNORECASE,
)
_OPP_NO_TRAVEL_RE = re.compile(
    r"\b(?:(?:does\s+not|doesn't|will\s+not)\s+(?:cover|include)\s+(?:travel|airfare|flights?)|no\s+(?:travel|airfare)\s+(?:allowance|support|coverage)|(?:travel|airfare)(?:\s+expenses?|\s+costs?)?\s+(?:are|is)\s+not\s+(?:covered|included)|not\s+cover\s+travel)\b",
    re.IGNORECASE,
)

# 2. Deadline patterns
_MONTH_NAME_PATTERN = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_EXPLICIT_DATE_RE = re.compile(
    rf"(?<!\d)\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}(?!\d)"
    rf"|\b{_MONTH_NAME_PATTERN}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAME_PATTERN},?\s+\d{{4}}\b",
    re.IGNORECASE,
)
_ROLLING_CLAIM_RE = re.compile(
    r"\b(?:rolling\s+(?:deadline|admissions?|basis)|apply\s+any\s?time|open\s+all\s+year|year[-\s]?round\s+applications?|continuous\s+admissions?|no\s+fixed\s+deadline)\b",
    re.IGNORECASE,
)
_DEADLINE_CONTEXT_RE = re.compile(
    r"\b(?:deadline|due|submit(?:ting|ted)?|submission|apply(?:ing)?|application|closing|closes?|intake|cycle|rolling|any\s?time|fixed\s+deadline)\b",
    re.IGNORECASE,
)
_PAST_EVENT_RE = re.compile(
    r"\b(?:graduated|earned|published|born|started\s+my|completed\s+my|worked\s+(?:from|at)|internship)\b",
    re.IGNORECASE,
)

# 3. Degree & nationality eligibility patterns
_DOC_BSC_ELIGIBLE_RE = re.compile(
    r"\b(?:eligible\s+(?:directly\s+)?with\s+(?:a\s+|my\s+)?B\.?Sc\.?|direct(?:ly)?\s+(?:eligible|entry)\s+(?:with|from)\s+(?:a\s+)?(?:B\.?Sc\.?|bachelor(?:'s)?)|no\s+Master(?:'s)?\s+(?:degree\s+)?required|without\s+(?:holding\s+)?a\s+Master(?:'s)?|bachelor(?:'s)?\s+(?:degree\s+)?(?:holders?|graduates?)\s+(?:are\s+)?(?:welcome|eligible)|open\s+to\s+B\.?Sc\.?|apply(?:ing)?\s+directly\s+(?:with|after)\s+(?:a\s+|my\s+)?B\.?Sc\.?)\b",
    re.IGNORECASE,
)
_OPP_MASTERS_REQUIRED_RE = re.compile(
    r"\b(?:Master(?:'s)?\s+degree\s+(?:is\s+)?required|must\s+hold\s+(?:a\s+)?(?:completed\s+)?(?:M\.?Sc\.?|Master(?:'s)?)|completed\s+(?:M\.?Sc\.?|Master(?:'s)?)\s+(?:degree\s+)?(?:is\s+)?required|(?:M\.?Sc\.?|Master(?:'s)?)\s+(?:is\s+)?(?:mandatory|required)|requires?\s+a\s+(?:completed\s+)?(?:M\.?Sc\.?|Master(?:'s)?)|not\s+(?:open|eligible)\s+(?:to|for)\s+bachelor(?:'s)?)\b",
    re.IGNORECASE,
)
_DOC_NATIONALITY_OPEN_RE = re.compile(
    r"\b(?:open\s+to\s+all\s+nationalities|open\s+to\s+international\s+(?:applicants?|students?|candidates?)|all\s+nationalities\s+(?:are\s+)?eligible|no\s+(?:nationality|citizenship)\s+restrictions?|(?:Egyptian|non-EU|international)\s+(?:applicants?|citizens?|nationals?|students?)\s+(?:are\s+)?eligible|eligible\s+(?:as\s+an?\s+)?(?:Egyptian|non-EU|international)\s+(?:applicant|citizen|national|student)?)\b",
    re.IGNORECASE,
)
_OPP_NATIONALITY_RESTRICTED_RE = re.compile(
    r"\b(?:(?:EU|EEA|EU/EEA|US|U\.S\.|UK|Canadian|domestic|home)\s+(?:citizens?|nationals?|residents?|applicants?|students?)\s+only|restricted\s+to\s+(?:domestic|EU|EEA|US|U\.S\.|local)\s+(?:applicants?|citizens?|students?)|only\s+(?:open\s+to\s+)?(?:EU|EEA|US|U\.S\.|domestic)\s+(?:citizens?|nationals?|applicants?)|citizens?\s+and\s+permanent\s+residents?\s+only|not\s+open\s+to\s+(?:international|non-EU)\s+(?:applicants?|students?)|Egyptian\s+(?:applicants?|nationals?|citizens?)\s+(?:are\s+)?not\s+eligible)\b",
    re.IGNORECASE,
)

# 4. Test waiver patterns
_DOC_ENGLISH_WAIVED_RE = re.compile(
    r"\b(?:(?:IELTS|TOEFL|English\s+(?:proficiency\s+)?test(?:\s+score)?)\s+(?:is\s+|are\s+)?(?:waived|not\s+required|exempt(?:ed)?)|no\s+(?:IELTS|TOEFL|English\s+(?:proficiency\s+)?test)\s+(?:is\s+)?required|exempt\s+from\s+(?:IELTS|TOEFL|English\s+(?:proficiency\s+)?testing?)|waiver\s+(?:of|for)\s+(?:IELTS|TOEFL))\b",
    re.IGNORECASE,
)
_OPP_ENGLISH_REQUIRED_RE = re.compile(
    r"\b(?:"
    r"(?<!\bno\s)(?:minimum\s+)?(?:IELTS(?:\s*/\s*TOEFL|\s+or\s+TOEFL)?|TOEFL(?:\s*/\s*IELTS|\s+or\s+IELTS)?|English\s+(?:proficiency|language)(?:\s+test)?)"
    r"(?:\s*\([^)]{1,40}\))?"
    r"(?:\s+(?:iBT|PBT|Academic|scores?|band|level|test|certificate|of|at\s+least|minimum|min|>=|≥|\d+(?:\.\d+)?\+?)){0,5}"
    r"\s+(?:(?:is|are)\s+)?(?<!\bnot\s)(?:required|mandatory)"
    r"|(?<!\bnot\s)requires?\s+(?:an?\s+)?(?:official\s+)?(?:IELTS|TOEFL)"
    r"|must\s+submit\s+(?:an?\s+)?(?:official\s+)?(?:IELTS|TOEFL)"
    r"|(?<!\bno\s)minimum\s+(?:IELTS|TOEFL)\s+(?:(?:score|band)(?:\s+of\s+\d+(?:\.\d+)?)?|of\s+\d+(?:\.\d+)?)"
    r"(?!\s+(?:is\s+|are\s+)?(?:waived|not\s+required|optional|exempt))"
    r")\b",
    re.IGNORECASE,
)
_DOC_GRE_WAIVED_RE = re.compile(
    r"\b(?:GRE\s+(?:scores?\s+)?(?:is\s+|are\s+)?(?:not\s+required|waived|optional|exempt)|no\s+GRE\s+(?:is\s+)?required|exempt\s+from\s+(?:the\s+)?GRE|without\s+(?:a\s+)?GRE)\b",
    re.IGNORECASE,
)
_OPP_GRE_REQUIRED_RE = re.compile(
    r"\b(?:GRE\s+(?:scores?\s+)?(?:is\s+|are\s+)?(?:required|mandatory)|requires?\s+(?:the\s+)?GRE|must\s+submit\s+(?:official\s+)?GRE)\b",
    re.IGNORECASE,
)

# 5. Duration & stipend patterns
_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "eighteen": 18,
    "twenty-four": 24,
    "thirty-six": 36,
}
_DURATION_RE = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve|eighteen|twenty-four|thirty-six)"
    r"[-\s]+(year|years|yr|yrs|month|months|mo|mos)\b"
    r"(?:\s+(B\.?Sc\.?|bachelor(?:'s)?|M\.?Sc\.?|master(?:'s)?|Ph\.?D\.?|doctorate|fellowship|program(?:me)?|degree))?",
    re.IGNORECASE,
)
_DOC_PAST_DEGREE_RE = re.compile(
    r"\b(?:completed\s+(?:a|my)|graduated\s+from|during\s+my|earned\s+(?:a|my)|hold\s+(?:a|my)|finished\s+(?:a|my))\b",
    re.IGNORECASE,
)
_STIPEND_CONTEXT_RE = re.compile(
    r"\b(?:stipend|allowance|salary|award|grant|living\s+support|funding|scholarship)\b",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT_RE = re.compile(
    r"(?:(?P<sym_pre>[$€£¥])|(?P<code_pre>USD|EUR|GBP|CHF|CAD|AUD|JPY)\s*)"
    r"(?P<amt1>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
    r"(?:\s*(?P<period1>(?:/|per\s+)?(?:month|mo|year|yr|annum)|monthly|annually|yearly))?"
    r"|"
    r"(?P<amt2>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*"
    r"(?P<code_post>USD|EUR|GBP|CHF|CAD|AUD|JPY|euros?|dollars?|pounds?|francs?|yen)"
    r"(?:\s*(?P<period2>(?:/|per\s+)?(?:month|mo|year|yr|annum)|monthly|annually|yearly))?",
    re.IGNORECASE,
)
_APPROX_FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CHF": 1.12,
    "CAD": 0.74,
    "AUD": 0.66,
    "JPY": 0.0067,
}


def _normalize_degree_tag(raw: str | None) -> str | None:
    if not raw:
        return None
    low = raw.lower().replace(".", "")
    if low.startswith(("bsc", "bachelor")):
        return "bsc"
    if low.startswith(("msc", "master")):
        return "msc"
    if low.startswith(("phd", "doctorate")):
        return "phd"
    return "program"


def _extract_durations(sentence: str) -> list[tuple[int, str | None, str]]:
    results: list[tuple[int, str | None, str]] = []
    for match in _DURATION_RE.finditer(sentence):
        num_raw = match.group(1).lower()
        num = int(num_raw) if num_raw.isdigit() else _WORD_NUMBERS.get(num_raw, 0)
        unit = match.group(2).lower()
        if num <= 0:
            continue
        months = num * 12 if unit.startswith(("year", "yr")) else num
        deg_tag = _normalize_degree_tag(match.group(3))
        results.append((months, deg_tag, match.group(0)))
    return results


def _normalize_currency(raw: str | None) -> str:
    if not raw:
        return "UNKNOWN"
    low = raw.strip().lower()
    if low in {"$", "usd"} or low.startswith("dollar"):
        return "USD"
    if low in {"€", "eur"} or low.startswith("euro"):
        return "EUR"
    if low in {"£", "gbp"} or low.startswith("pound"):
        return "GBP"
    if low == "chf" or low.startswith("franc"):
        return "CHF"
    if low == "cad":
        return "CAD"
    if low == "aud":
        return "AUD"
    if low in {"¥", "jpy", "yen"}:
        return "JPY"
    return "UNKNOWN"


def _extract_stipend_amounts(sentence: str) -> list[tuple[float, str, str, str]]:
    """Return list of ``(normalized_monthly_or_raw, currency, period_kind, raw_match)``."""
    has_stipend_ctx = bool(_STIPEND_CONTEXT_RE.search(sentence))
    results: list[tuple[float, str, str, str]] = []
    for match in _CURRENCY_AMOUNT_RE.finditer(sentence):
        amt_str = match.group("amt1") or match.group("amt2")
        cur_str = match.group("sym_pre") or match.group("code_pre") or match.group("code_post")
        period_str = (match.group("period1") or match.group("period2") or "").lower()

        if not period_str and not has_stipend_ctx:
            continue

        amount = float(amt_str.replace(",", ""))
        currency = _normalize_currency(cur_str)
        if any(k in period_str for k in ("year", "yr", "annum", "annual")):
            norm_amount = amount / 12.0
            period_kind = "monthly_equiv"
        elif any(k in period_str for k in ("month", "mo")):
            norm_amount = amount
            period_kind = "monthly_equiv"
        else:
            norm_amount = amount
            period_kind = "unspecified"
        results.append((norm_amount, currency, period_kind, match.group(0)))
    return results


def _extract_deadline_claims(sentence: str, *, is_document: bool) -> list[str]:
    """Extract normalized deadline tokens (``YYYY-MM-DD``, ``Rolling``, ``Closed``) from a sentence."""
    has_ctx = bool(_DEADLINE_CONTEXT_RE.search(sentence))
    if is_document and not has_ctx:
        return []
    if is_document and _PAST_EVENT_RE.search(sentence) and not re.search(r"\b(deadline|due|submit|apply|rolling)\b", sentence, re.IGNORECASE):
        return []

    claims: list[str] = []
    for m in _EXPLICIT_DATE_RE.finditer(sentence):
        norm = dates.normalize_deadline(m.group(0))
        if norm not in {"Unspecified", "Rolling"} and norm not in claims:
            claims.append(norm)

    if _ROLLING_CLAIM_RE.search(sentence):
        if "Rolling" not in claims:
            claims.append("Rolling")
    elif not claims and not is_document and has_ctx:
        norm = dates.normalize_deadline(sentence)
        if norm in {"Rolling", "Closed"} or re.fullmatch(r"\d{4}-\d{2}-\d{2}", norm):
            claims.append(norm)

    return claims


def detect_unsupported_claims(
    document_text: str,
    opportunity_text: str,
) -> list[UnsupportedClaimFlag]:
    """Cross-check every sentence of ``document_text`` against ``opportunity_text`` for contradictions."""
    if not document_text or not opportunity_text:
        return []

    doc_sentences = [s for s, _, _ in _split_sentences_with_offsets(document_text)]
    opp_sentences = [s for s, _, _ in _split_sentences_with_offsets(opportunity_text)]
    if not doc_sentences or not opp_sentences:
        return []

    flags: list[UnsupportedClaimFlag] = []
    seen: set[tuple[str, str, str]] = set()

    def _add_flag(category: str, severity: str, claim_quote: str, opp_quote: str, explanation: str) -> None:
        key = (category, claim_quote, opp_quote)
        if key in seen:
            return
        seen.add(key)
        flags.append(
            UnsupportedClaimFlag(
                category=category,
                severity=severity,
                claim_quote=claim_quote,
                opportunity_quote=opp_quote,
                explanation=explanation,
            )
        )

    opp_has_deadline_ctx = bool(_DEADLINE_CONTEXT_RE.search(opportunity_text))
    opp_features: list[dict[str, Any]] = []
    for opp_sent in opp_sentences:
        opp_deadlines = _extract_deadline_claims(opp_sent, is_document=False)
        if not opp_deadlines and opp_has_deadline_ctx and _EXPLICIT_DATE_RE.search(opp_sent):
            opp_deadlines = [
                norm
                for m in _EXPLICIT_DATE_RE.finditer(opp_sent)
                if (norm := dates.normalize_deadline(m.group(0))) != "Unspecified"
            ]
        opp_features.append(
            {
                "sent": opp_sent,
                "no_fund": bool(_OPP_NO_FUNDING_RE.search(opp_sent)),
                "no_stipend": bool(_OPP_NO_STIPEND_RE.search(opp_sent)),
                "no_travel": bool(_OPP_NO_TRAVEL_RE.search(opp_sent)),
                "deadlines": opp_deadlines,
                "masters_req": bool(_OPP_MASTERS_REQUIRED_RE.search(opp_sent)),
                "nat_restricted": bool(_OPP_NATIONALITY_RESTRICTED_RE.search(opp_sent)),
                "eng_req": bool(_OPP_ENGLISH_REQUIRED_RE.search(opp_sent)),
                "gre_req": bool(_OPP_GRE_REQUIRED_RE.search(opp_sent)),
                "durations": _extract_durations(opp_sent),
                "amounts": _extract_stipend_amounts(opp_sent),
            }
        )

    for doc_sent in doc_sentences:
        doc_full_fund = bool(_DOC_FULL_FUNDING_RE.search(doc_sent))
        doc_stipend = bool(_DOC_STIPEND_RE.search(doc_sent))
        doc_travel = bool(_DOC_TRAVEL_RE.search(doc_sent))
        doc_deadlines = _extract_deadline_claims(doc_sent, is_document=True)
        doc_bsc = bool(_DOC_BSC_ELIGIBLE_RE.search(doc_sent))
        doc_nat_open = bool(_DOC_NATIONALITY_OPEN_RE.search(doc_sent))
        doc_eng_waived = bool(_DOC_ENGLISH_WAIVED_RE.search(doc_sent))
        doc_gre_waived = bool(_DOC_GRE_WAIVED_RE.search(doc_sent))
        doc_durations = (
            []
            if _DOC_PAST_DEGREE_RE.search(doc_sent)
            and not re.search(r"\b(?:this|proposed|target|upcoming)\s+(?:program|programme|fellowship|M\.?Sc\.?|Ph\.?D\.?|degree)\b", doc_sent, re.IGNORECASE)
            else _extract_durations(doc_sent)
        )
        doc_amounts = _extract_stipend_amounts(doc_sent)

        for opp in opp_features:
            opp_sent = opp["sent"]
            # 1. Funding contradictions
            opp_no_fund = opp["no_fund"]
            opp_no_stipend = opp["no_stipend"]
            opp_no_travel = opp["no_travel"]

            if (doc_full_fund and (opp_no_fund or opp_no_stipend or opp_no_travel)) or (
                doc_stipend and (opp_no_fund or opp_no_stipend)
            ) or (doc_travel and (opp_no_fund or opp_no_travel)):
                _add_flag(
                    "funding_contradiction",
                    "high",
                    doc_sent,
                    opp_sent,
                    "Document claims full funding, stipend, or travel coverage that contradicts the opportunity's funding terms.",
                )

            # 2. Deadline contradictions
            if doc_deadlines:
                for d_dl in doc_deadlines:
                    for o_dl in opp["deadlines"]:
                        if d_dl != o_dl:
                            _add_flag(
                                "deadline_contradiction",
                                "high",
                                doc_sent,
                                opp_sent,
                                f"Document references deadline '{d_dl}', which contradicts opportunity deadline '{o_dl}'.",
                            )

            # 3. Degree & nationality eligibility contradictions
            if doc_bsc and opp["masters_req"]:
                _add_flag(
                    "degree_eligibility_contradiction",
                    "high",
                    doc_sent,
                    opp_sent,
                    "Document claims direct eligibility with a B.Sc., whereas the opportunity requires a completed Master's degree.",
                )
            if doc_nat_open and opp["nat_restricted"]:
                _add_flag(
                    "degree_eligibility_contradiction",
                    "high",
                    doc_sent,
                    opp_sent,
                    "Document claims open/Egyptian eligibility, whereas the opportunity restricts eligibility by citizenship or residency.",
                )

            # 4. Test waiver contradictions
            if doc_eng_waived and opp["eng_req"]:
                _add_flag(
                    "test_waiver_contradiction",
                    "high",
                    doc_sent,
                    opp_sent,
                    "Document claims an English proficiency test waiver, whereas the opportunity explicitly requires IELTS/TOEFL.",
                )
            if doc_gre_waived and opp["gre_req"]:
                _add_flag(
                    "test_waiver_contradiction",
                    "medium",
                    doc_sent,
                    opp_sent,
                    "Document claims the GRE is waived or not required, whereas the opportunity explicitly requires GRE scores.",
                )

            # 5. Duration & stipend contradictions
            if doc_durations:
                for d_months, d_deg, d_raw in doc_durations:
                    for o_months, o_deg, o_raw in opp["durations"]:
                        if d_deg and o_deg and d_deg != o_deg and "program" not in {d_deg, o_deg}:
                            continue
                        if d_months != o_months:
                            _add_flag(
                                "duration_stipend_contradiction",
                                "medium",
                                doc_sent,
                                opp_sent,
                                f"Document claims duration '{d_raw}' ({d_months} months), whereas opportunity states '{o_raw}' ({o_months} months).",
                            )

            if doc_amounts:
                for d_amt, d_cur, d_per, d_raw in doc_amounts:
                    for o_amt, o_cur, o_per, o_raw in opp["amounts"]:
                        if d_per != o_per and "unspecified" in {d_per, o_per}:
                            continue
                        same_or_unknown_cur = d_cur == o_cur or "UNKNOWN" in {d_cur, o_cur}
                        if same_or_unknown_cur:
                            rel_diff = abs(d_amt - o_amt) / max(d_amt, o_amt, 1.0)
                            is_contradiction = rel_diff > 0.05
                        else:
                            d_rate = _APPROX_FX_TO_USD.get(d_cur)
                            o_rate = _APPROX_FX_TO_USD.get(o_cur)
                            if d_rate is not None and o_rate is not None:
                                d_usd = d_amt * d_rate
                                o_usd = o_amt * o_rate
                                rel_diff = abs(d_usd - o_usd) / max(d_usd, o_usd, 1.0)
                                is_contradiction = rel_diff > 0.15
                            else:
                                is_contradiction = False
                        if is_contradiction:
                            _add_flag(
                                "duration_stipend_contradiction",
                                "medium",
                                doc_sent,
                                opp_sent,
                                f"Document states stipend/amount '{d_raw}', which contradicts opportunity figure '{o_raw}'.",
                            )

    return flags


# ---------------------------------------------------------------------------
# Document review orchestration & rendering
# ---------------------------------------------------------------------------


def _verify_quote_in_document(document_text: str, criterion_id: str, quote: str) -> EvidenceSpan | None:
    q = (quote or "").strip()
    if not q:
        return None
    idx = document_text.find(q)
    if idx < 0:
        return None
    return EvidenceSpan(
        criterion_id=criterion_id,
        quote=q,
        start_char=idx,
        end_char=idx + len(q),
        verified_in_document=True,
    )


def _score_criterion_heuristic(
    document_text: str,
    criterion: RubricCriterion,
) -> CriterionEvaluation:
    matched_signals = _match_signals_in_text(document_text, criterion.positive_signals)
    evidence_spans = extract_evidence_spans(document_text, criterion, max_spans=2)

    target_signals = min(max(len(criterion.positive_signals), 1), 4)
    signal_ratio = min(len(matched_signals) / target_signals, 1.0)
    evidence_pts = min(len(evidence_spans), 2) * 15.0
    score = signal_ratio * 70.0 + evidence_pts

    if criterion.required_evidence and not evidence_spans:
        score = min(score, 40.0)

    score = round(max(0.0, min(100.0, score)), 2)

    missing = [s for s in criterion.positive_signals if s not in matched_signals][:3]
    if evidence_spans and matched_signals:
        feedback = f"Matched {len(matched_signals)} signal(s) ({', '.join(matched_signals[:3])}) with {len(evidence_spans)} verified evidence span(s)."
    elif criterion.required_evidence and not evidence_spans:
        feedback = "No verbatim supporting evidence found for this required criterion."
    else:
        feedback = "Limited explicit evidence detected for this criterion."
    if missing:
        feedback += f" Consider strengthening with signals such as: {', '.join(missing)}."

    return CriterionEvaluation(
        criterion_id=criterion.id,
        criterion_name=criterion.name,
        score=score,
        weight=criterion.weight,
        matched_signals=matched_signals,
        evidence_spans=evidence_spans,
        feedback=feedback,
    )


def _invoke_llm_review_fn(
    llm_review_fn: Callable[..., Any],
    document_text: str,
    opportunity_text: str,
    rubric: ReviewRubric,
) -> Any:
    sig = inspect.signature(llm_review_fn)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return llm_review_fn(
            document_text=document_text,
            opportunity_text=opportunity_text,
            rubric=rubric,
        )
    kwargs: dict[str, Any] = {}
    if "document_text" in params:
        kwargs["document_text"] = document_text
    if "opportunity_text" in params:
        kwargs["opportunity_text"] = opportunity_text
    if "rubric" in params:
        kwargs["rubric"] = rubric
    if len(kwargs) == len(params) or kwargs:
        try:
            return llm_review_fn(**kwargs)
        except TypeError:
            pass
    positional_count = sum(
        1
        for p in params.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    )
    if positional_count >= 3 or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values()):
        return llm_review_fn(document_text, opportunity_text, rubric)
    if positional_count == 2:
        return llm_review_fn(document_text, opportunity_text)
    if positional_count == 1:
        return llm_review_fn(document_text)
    return llm_review_fn()


def _normalize_llm_payload(
    raw_result: Any,
    document_text: str,
    rubric: ReviewRubric,
) -> tuple[list[CriterionEvaluation], str]:
    summary = ""
    raw_items: list[Any] = []

    if isinstance(raw_result, ReviewReport):
        summary = raw_result.summary
        raw_items = list(raw_result.criteria_results)
    elif isinstance(raw_result, dict):
        summary = str(raw_result.get("summary") or "")
        raw_items = list(raw_result.get("criteria_results") or raw_result.get("criteria") or [])
    elif isinstance(raw_result, list):
        raw_items = raw_result

    by_id: dict[str, Any] = {}
    for item in raw_items:
        cid = item.criterion_id if isinstance(item, CriterionEvaluation) else (item.get("criterion_id") or item.get("id"))
        if cid:
            by_id[str(cid)] = item

    evaluated: list[CriterionEvaluation] = []
    for criterion in rubric.criteria:
        raw_item = by_id.get(criterion.id)
        if raw_item is None:
            evaluated.append(_score_criterion_heuristic(document_text, criterion))
            continue

        if isinstance(raw_item, CriterionEvaluation):
            item_score = raw_item.score
            item_signals = list(raw_item.matched_signals)
            raw_spans = [s.quote for s in raw_item.evidence_spans]
            item_feedback = raw_item.feedback
        else:
            item_score = float(raw_item.get("score", 0.0))
            item_signals = [str(s) for s in (raw_item.get("matched_signals") or [])]
            raw_spans = []
            for sp in raw_item.get("evidence_spans") or raw_item.get("evidence_quotes") or []:
                if isinstance(sp, EvidenceSpan):
                    raw_spans.append(sp.quote)
                elif isinstance(sp, dict) and sp.get("quote"):
                    raw_spans.append(str(sp["quote"]))
                elif isinstance(sp, str):
                    raw_spans.append(sp)
            item_feedback = str(raw_item.get("feedback") or "")

        verified_spans: list[EvidenceSpan] = []
        for quote in raw_spans:
            verified = _verify_quote_in_document(document_text, criterion.id, quote)
            if verified is not None:
                verified_spans.append(verified)

        if not verified_spans:
            verified_spans = extract_evidence_spans(document_text, criterion, max_spans=2)

        if not item_signals:
            item_signals = _match_signals_in_text(document_text, criterion.positive_signals)

        clamped_score = round(max(0.0, min(100.0, item_score)), 2)
        evaluated.append(
            CriterionEvaluation(
                criterion_id=criterion.id,
                criterion_name=criterion.name,
                score=clamped_score,
                weight=criterion.weight,
                matched_signals=item_signals,
                evidence_spans=verified_spans,
                feedback=item_feedback or "Evaluated with verified document evidence.",
            )
        )

    return evaluated, summary


def review_document(
    document_text: str,
    opportunity_text: str = "",
    rubric: str | Path = "sop_review",
    rubrics_dir: str | Path | None = None,
    llm_review_fn: Callable[..., Any] | None = None,
) -> ReviewReport:
    """Review ``document_text`` against ``rubric`` and cross-check claims with ``opportunity_text``."""
    loaded_rubric = load_rubric(rubric, rubrics_dir=rubrics_dir)

    summary = ""
    if llm_review_fn is not None:
        raw_llm = _invoke_llm_review_fn(llm_review_fn, document_text, opportunity_text, loaded_rubric)
        criteria_results, summary = _normalize_llm_payload(raw_llm, document_text, loaded_rubric)
    else:
        criteria_results = [
            _score_criterion_heuristic(document_text, criterion)
            for criterion in loaded_rubric.criteria
        ]

    total_weight = sum(c.weight for c in criteria_results if c.weight > 0)
    if total_weight > 0:
        overall_score = round(
            sum(c.score * c.weight for c in criteria_results if c.weight > 0) / total_weight,
            2,
        )
    elif criteria_results:
        overall_score = round(sum(c.score for c in criteria_results) / len(criteria_results), 2)
    else:
        overall_score = 0.0

    unsupported_claims = detect_unsupported_claims(document_text, opportunity_text)

    if not summary:
        strongest = max(criteria_results, key=lambda c: c.score).criterion_name if criteria_results else "N/A"
        weakest = min(criteria_results, key=lambda c: c.score).criterion_name if criteria_results else "N/A"
        summary = (
            f"Overall score: {overall_score:.1f}/100 across {len(criteria_results)} criteria. "
            f"Strongest area: {strongest}. Needs most work: {weakest}. "
            f"Unsupported claim flags: {len(unsupported_claims)}."
        )

    return ReviewReport(
        rubric_id=loaded_rubric.id,
        rubric_name=loaded_rubric.name,
        overall_score=overall_score,
        criteria_results=criteria_results,
        unsupported_claims=unsupported_claims,
        summary=summary,
    )


def render_review_markdown(report: ReviewReport) -> str:
    """Render a ``ReviewReport`` as structured Markdown."""
    lines: list[str] = [
        f"# {report.rubric_name} (`{report.rubric_id}`)",
        "",
        f"**Overall Score:** {report.overall_score:.1f} / 100",
        "",
        report.summary,
        "",
        "## Unsupported Claims & Contradictions",
        "",
    ]

    if not report.unsupported_claims:
        lines.append("None detected.")
    else:
        for idx, flag in enumerate(report.unsupported_claims, start=1):
            lines.extend(
                [
                    f"### {idx}. `{flag.category}` ({flag.severity})",
                    f"- **Document claim:** \"{flag.claim_quote}\"",
                    f"- **Opportunity text:** \"{flag.opportunity_quote}\"",
                    f"- **Explanation:** {flag.explanation}",
                    "",
                ]
            )

    lines.extend(["", "## Criteria Breakdown", ""])
    for crit in report.criteria_results:
        lines.extend(
            [
                f"### {crit.criterion_name} (`{crit.criterion_id}`) — {crit.score:.1f}/100 (weight {crit.weight:.2f})",
                f"- **Matched signals:** {', '.join(crit.matched_signals) if crit.matched_signals else 'None'}",
                f"- **Feedback:** {crit.feedback}",
            ]
        )
        if crit.evidence_spans:
            lines.append("- **Verified evidence:**")
            for span in crit.evidence_spans:
                lines.append(
                    f"  - [{span.start_char}:{span.end_char}] (verified={span.verified_in_document}): \"{span.quote}\""
                )
        else:
            lines.append("- **Verified evidence:** None")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
