"""Data-driven applicant profile schemas, loaders, and security validation."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
import yaml

from src.core import config
from src.store import writer

FORBIDDEN_CREDENTIAL_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
        "api_key",
        "apikey",
        "private_key",
        "auth_token",
        "credit_card",
        "ssn",
        "passport_number",
    }
)

_FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "api_key",
    "apikey",
    "private_key",
    "auth_token",
    "credit_card",
    "ssn",
    "passport_number",
)

_FORBIDDEN_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s\"'=:,;({\[])gsk_[A-Za-z0-9_-]{4,}"),
    re.compile(r"(?:^|[\s\"'=:,;({\[])AIza[A-Za-z0-9_-]{4,}"),
    re.compile(r"(?:^|[\s\"'=:,;({\[])sk-[A-Za-z0-9_-]{4,}"),
    re.compile(r"(?:^|[\s\"'=:,;({\[])Bearer\s+[A-Za-z0-9._~+/=-]{4,}"),
)

_SUPPORTED_EXTENSIONS: tuple[str, ...] = (".yaml", ".yml", ".json")


def _normalize_key_name(key: Any) -> str:
    return str(key or "").strip().lower().replace("-", "_").replace(" ", "_")


def _assert_no_forbidden_keys(payload: Any, path: str = "") -> None:
    """Reject credential, secret, or sensitive PII keys and API key values anywhere in a profile structure."""
    if isinstance(payload, dict):
        for raw_key, value in payload.items():
            norm = _normalize_key_name(raw_key)
            key_path = f"{path}.{raw_key}" if path else str(raw_key)
            if norm in FORBIDDEN_CREDENTIAL_KEYS or any(sub in norm for sub in _FORBIDDEN_KEY_SUBSTRINGS):
                raise ValueError(
                    f"Forbidden credential or sensitive key '{key_path}' is not allowed in applicant profiles"
                )
            _assert_no_forbidden_keys(value, path=key_path)
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            _assert_no_forbidden_keys(item, path=f"{path}[{idx}]")
    elif isinstance(payload, str):
        for pat in _FORBIDDEN_VALUE_PATTERNS:
            if pat.search(payload):
                raise ValueError(
                    f"Forbidden credential value detected at '{path or 'profile'}': "
                    "API keys and bearer tokens are not allowed in applicant profiles"
                )


def _strip_string_list(values: list[str] | tuple[str, ...] | None) -> list[str]:
    if not values:
        return []
    cleaned: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if text:
            cleaned.append(text)
    return cleaned


class ApplicantProfileData(BaseModel):
    """Structured applicant profile used across evaluation and application checklists."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    degree_held: str = ""
    field: str = ""
    target_degrees: list[str] = Field(default_factory=list)
    target_fields: list[str] = Field(default_factory=list)
    citizenship: str = ""
    gpa: float | None = None
    gpa_scale: float = 4.0
    funding_requirement: str = "full"
    languages: list[str] = Field(default_factory=list)
    english_test: str = "None"
    gre_score: int | None = None
    ready_documents: list[str] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""

    @model_validator(mode="before")
    @classmethod
    def _validate_no_credentials(cls, data: Any) -> Any:
        if isinstance(data, dict):
            _assert_no_forbidden_keys(data)
        return data

    @field_validator("id", "name")
    @classmethod
    def _validate_non_empty_id_and_name(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("Profile id and name must be non-empty strings")
        return text

    @field_validator(
        "degree_held",
        "field",
        "citizenship",
        "funding_requirement",
        "english_test",
        "summary",
        mode="before",
    )
    @classmethod
    def _normalize_optional_str(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("target_degrees", "target_fields", "languages", "ready_documents", mode="before")
    @classmethod
    def _normalize_str_lists(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, (list, tuple)):
            return _strip_string_list(list(value))
        raise ValueError("Expected a list of strings")

    @field_validator("gpa")
    @classmethod
    def _validate_gpa(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("gpa must be non-negative")
        return value

    @field_validator("gpa_scale")
    @classmethod
    def _validate_gpa_scale(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("gpa_scale must be positive")
        return value

    @field_validator("gre_score")
    @classmethod
    def _validate_gre_score(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("gre_score must be non-negative")
        return value

    @field_validator("constraints", mode="before")
    @classmethod
    def _validate_constraints(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("constraints must be a mapping")
        _assert_no_forbidden_keys(value, path="constraints")
        return dict(value)

    def to_prompt_text(self) -> str:
        """Render a concise prompt-ready description of the applicant profile."""
        lines: list[str] = [
            f"Profile ID: {self.id}",
            f"Name: {self.name}",
            f"Degree Held: {self.degree_held or 'Unspecified'}",
            f"Field: {self.field or 'Unspecified'}",
            f"Target Degrees: {', '.join(self.target_degrees) or 'Unspecified'}",
            f"Target Fields: {', '.join(self.target_fields) or 'Unspecified'}",
            f"Citizenship: {self.citizenship or 'Unspecified'}",
        ]
        if self.gpa is not None:
            lines.append(f"GPA: {self.gpa:.2f} / {self.gpa_scale:.2f}")
        lines.extend(
            [
                f"Funding Requirement: {self.funding_requirement or 'Unspecified'}",
                f"Languages: {', '.join(self.languages) or 'Unspecified'}",
                f"English Test: {self.english_test or 'None'}",
                f"GRE Score: {self.gre_score if self.gre_score is not None else 'None'}",
                f"Ready Documents: {', '.join(self.ready_documents) or 'None'}",
            ]
        )
        if self.constraints:
            constraint_parts = [f"{k}={v}" for k, v in sorted(self.constraints.items())]
            lines.append(f"Constraints: {', '.join(constraint_parts)}")
        if self.summary:
            lines.append(f"Summary: {self.summary}")
        return "\n".join(lines)

    def to_constraints_dict(self) -> dict[str, Any]:
        """Return structured profile attributes merged with explicit constraint flags."""
        payload: dict[str, Any] = dict(self.constraints)
        payload.update(
            {
                "id": self.id,
                "name": self.name,
                "degree_held": self.degree_held,
                "field": self.field,
                "target_degrees": list(self.target_degrees),
                "target_fields": list(self.target_fields),
                "citizenship": self.citizenship,
                "gpa": self.gpa,
                "gpa_scale": self.gpa_scale,
                "funding_requirement": self.funding_requirement,
                "languages": list(self.languages),
                "english_test": self.english_test,
                "gre_score": self.gre_score,
                "ready_documents": list(self.ready_documents),
                "constraints": dict(self.constraints),
                "summary": self.summary,
            }
        )
        return payload


def default_profiles_dir() -> Path:
    """Return `<PROJECT_ROOT>/config/profiles`."""
    return Path(__file__).resolve().parents[2] / "config" / "profiles"


def _resolve_profiles_dir(profiles_dir: str | Path | None = None) -> Path:
    return Path(profiles_dir) if profiles_dir is not None else default_profiles_dir()


def _resolve_db_path(db_path: str | None = None) -> Path:
    return Path(db_path or getattr(config, "DB_FILE", None) or config.PROCESSED_SQLITE_DB)


def _open_readonly_sqlite(db_file: Path) -> sqlite3.Connection | None:
    if not db_file.exists() or not db_file.is_file():
        return None
    uri = f"{db_file.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_profile_file(file_path: Path) -> ApplicantProfileData:
    raw_text = file_path.read_text(encoding="utf-8")
    suffix = file_path.suffix.lower()
    if suffix == ".json":
        loaded = json.loads(raw_text)
    elif suffix in (".yaml", ".yml"):
        loaded = yaml.safe_load(raw_text)
    else:
        raise ValueError(f"Unsupported profile file extension: {file_path.suffix}")

    if not isinstance(loaded, dict):
        raise ValueError(f"Profile file '{file_path}' must contain a mapping object")

    _assert_no_forbidden_keys(loaded)
    return ApplicantProfileData.model_validate(loaded)


def _profile_from_sqlite_row(row: sqlite3.Row | dict[str, Any]) -> ApplicantProfileData:
    row_dict = dict(row)
    raw_constraints = row_dict.get("constraints_json") or "{}"
    parsed_constraints: Any
    if isinstance(raw_constraints, str):
        parsed_constraints = json.loads(raw_constraints) if raw_constraints.strip() else {}
    elif isinstance(raw_constraints, dict):
        parsed_constraints = dict(raw_constraints)
    else:
        parsed_constraints = {}

    if not isinstance(parsed_constraints, dict):
        raise ValueError("Stored profile constraints_json must decode to a JSON object")

    _assert_no_forbidden_keys(parsed_constraints)

    nested_constraints = parsed_constraints.get("constraints")
    constraints_dict: dict[str, Any] = (
        dict(nested_constraints) if isinstance(nested_constraints, dict) else {}
    )
    known_fields = set(ApplicantProfileData.model_fields)
    for k, v in parsed_constraints.items():
        if k not in known_fields and k not in constraints_dict:
            constraints_dict[k] = v

    profile_id = str(parsed_constraints.get("id") or row_dict.get("profile_id") or row_dict.get("id") or "").strip()
    name = str(parsed_constraints.get("name") or row_dict.get("name") or profile_id).strip()
    summary = str(parsed_constraints.get("summary") or row_dict.get("profile_text") or "").strip()

    model_payload: dict[str, Any] = {
        "id": profile_id,
        "name": name,
        "degree_held": parsed_constraints.get("degree_held", ""),
        "field": parsed_constraints.get("field", ""),
        "target_degrees": parsed_constraints.get("target_degrees", []),
        "target_fields": parsed_constraints.get("target_fields", []),
        "citizenship": parsed_constraints.get("citizenship", ""),
        "gpa": parsed_constraints.get("gpa"),
        "gpa_scale": parsed_constraints.get("gpa_scale", 4.0) or 4.0,
        "funding_requirement": parsed_constraints.get("funding_requirement", "full") or "full",
        "languages": parsed_constraints.get("languages", []),
        "english_test": parsed_constraints.get("english_test", "None") or "None",
        "gre_score": parsed_constraints.get("gre_score"),
        "ready_documents": parsed_constraints.get("ready_documents", []),
        "constraints": constraints_dict,
        "summary": summary,
    }
    _assert_no_forbidden_keys(model_payload)
    return ApplicantProfileData.model_validate(model_payload)


def _list_sqlite_profiles(db_file: Path) -> list[dict[str, Any]]:
    conn = _open_readonly_sqlite(db_file)
    if conn is None:
        return []
    try:
        table_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='profiles'"
        ).fetchone()
        if table_row is None:
            return []
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
        pk_col = "profile_id" if "profile_id" in cols else "id"
        rows = conn.execute(f"SELECT * FROM profiles ORDER BY {pk_col} ASC").fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            profile = _profile_from_sqlite_row(row)
            results.append(
                {
                    "id": profile.id,
                    "name": profile.name,
                    "degree_held": profile.degree_held,
                    "field": profile.field,
                    "target_degrees": list(profile.target_degrees),
                    "funding_requirement": profile.funding_requirement,
                    "source": "sqlite",
                    "path": None,
                }
            )
        return results
    finally:
        conn.close()


def list_profiles(
    profiles_dir: str | Path | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Discover available YAML/JSON profile templates and SQLite stored profiles."""
    target_dir = _resolve_profiles_dir(profiles_dir)
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if target_dir.exists() and target_dir.is_dir():
        files = sorted(
            p for p in target_dir.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
        )
        for file_path in files:
            profile = _parse_profile_file(file_path)
            seen_ids.add(profile.id)
            entries.append(
                {
                    "id": profile.id,
                    "name": profile.name,
                    "degree_held": profile.degree_held,
                    "field": profile.field,
                    "target_degrees": list(profile.target_degrees),
                    "funding_requirement": profile.funding_requirement,
                    "source": "file",
                    "path": str(file_path),
                }
            )

    db_entries = _list_sqlite_profiles(_resolve_db_path(db_path))
    for item in db_entries:
        if item["id"] in seen_ids:
            continue
        seen_ids.add(item["id"])
        entries.append(item)

    return entries


def _load_profile_from_sqlite(profile_id: str, db_file: Path) -> ApplicantProfileData | None:
    conn = _open_readonly_sqlite(db_file)
    if conn is None:
        return None
    try:
        table_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='profiles'"
        ).fetchone()
        if table_row is None:
            return None
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
        pk_col = "profile_id" if "profile_id" in cols else "id"
        row = conn.execute(
            f"SELECT * FROM profiles WHERE {pk_col} = ? LIMIT 1",
            (profile_id,),
        ).fetchone()
        if row is None:
            return None
        return _profile_from_sqlite_row(row)
    finally:
        conn.close()


def load_profile(
    source: str | Path,
    profiles_dir: str | Path | None = None,
    db_path: str | None = None,
) -> ApplicantProfileData:
    """Load and validate an applicant profile from path, template name, or SQLite store."""
    target_dir = _resolve_profiles_dir(profiles_dir)
    source_str = str(source).strip()
    if not source_str:
        raise ValueError("Profile source must not be empty")

    candidate_path = Path(source_str)
    looks_like_file = (
        isinstance(source, Path)
        or candidate_path.suffix.lower() in _SUPPORTED_EXTENSIONS
        or "/" in source_str
        or "\\" in source_str
        or candidate_path.exists()
    )

    if looks_like_file:
        if candidate_path.exists() and candidate_path.is_file():
            return _parse_profile_file(candidate_path)
        relative_candidate = target_dir / source_str
        if relative_candidate.exists() and relative_candidate.is_file():
            return _parse_profile_file(relative_candidate)
        raise FileNotFoundError(f"Profile file not found: {source_str}")

    if target_dir.exists() and target_dir.is_dir():
        for ext in _SUPPORTED_EXTENSIONS:
            named_file = target_dir / f"{source_str}{ext}"
            if named_file.exists() and named_file.is_file():
                return _parse_profile_file(named_file)

        for file_path in sorted(target_dir.iterdir()):
            if file_path.is_file() and file_path.suffix.lower() in _SUPPORTED_EXTENSIONS:
                profile = _parse_profile_file(file_path)
                if profile.id == source_str:
                    return profile

    db_profile = _load_profile_from_sqlite(source_str, _resolve_db_path(db_path))
    if db_profile is not None:
        return db_profile

    raise LookupError(f"Applicant profile '{source_str}' not found")


def save_profile_to_store(
    profile: ApplicantProfileData,
    db_path: str | None = None,
) -> None:
    """Persist a validated applicant profile into the SQLite profiles table."""
    _assert_no_forbidden_keys(profile.model_dump())
    writer.upsert_profile(
        profile_id=profile.id,
        name=profile.name,
        profile_text=profile.to_prompt_text(),
        constraints_json=profile.to_constraints_dict(),
        db_path=db_path,
    )
