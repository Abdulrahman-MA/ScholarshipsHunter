"""Canonical identity, URL hashing, and legacy alias deduplication helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import json
from typing import Any
import urllib.parse

from src.core import http_client

_PLACEHOLDER_VALUES = frozenset({"unspecified", "nan", "none", "n/a"})
_TITLE_PREFIXES = ("[GS]", "[GSS]", "[HS]", "[CS]", "[CTS]", "[OG]")


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in _PLACEHOLDER_VALUES:
        return ""
    return s


def _is_http_url(val: str) -> bool:
    return val.lower().startswith(("http://", "https://"))


def raw_md5(text: str) -> str:
    """Return the MD5 hex digest of stripped UTF-8 text."""
    return hashlib.md5((text or "").strip().encode("utf-8")).hexdigest()


def url_hash(url: str) -> str:
    """Return the MD5 hex digest of a canonicalized URL, or empty string if blank."""
    raw = (url or "").strip()
    if not raw:
        return ""
    normalized = http_client.canonicalize_url(raw) if _is_http_url(raw) else raw
    return raw_md5(normalized)


def get_hash(text_or_row: str | Mapping[str, Any]) -> str:
    """Hash a string or row mapping compatibly with queue_store.get_hash."""
    if isinstance(text_or_row, Mapping):
        link = _clean_str(
            text_or_row.get("link")
            or text_or_row.get("Link")
            or text_or_row.get("url")
            or text_or_row.get("canonical_url")
        )
        if _is_http_url(link):
            return raw_md5(http_client.canonicalize_url(link))
        fallback = _clean_str(
            text_or_row.get("canonical_key")
            or text_or_row.get("text")
            or text_or_row.get("raw_text")
            or text_or_row.get("title")
            or text_or_row.get("Title")
            or text_or_row.get("program_name")
            or text_or_row.get("Program Name")
        )
        if fallback:
            return raw_md5(fallback)
        return raw_md5(json.dumps(dict(text_or_row), sort_keys=True, ensure_ascii=False))

    s = str(text_or_row or "").strip()
    if _is_http_url(s):
        s = http_client.canonicalize_url(s)
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def canonical_key_for_row(
    row_or_link: Mapping[str, Any] | str,
    title: str = "",
    institution: str = "",
) -> str:
    """Return the canonical identity key for a row mapping or (link, title, institution)."""
    if isinstance(row_or_link, Mapping):
        existing = str(row_or_link.get("canonical_key") or "").strip()
        if existing:
            return existing
        link_val = str(
            row_or_link.get("Link")
            or row_or_link.get("link")
            or row_or_link.get("url")
            or row_or_link.get("canonical_url")
            or ""
        ).strip()
        title_val = str(
            row_or_link.get("Title")
            or row_or_link.get("title")
            or row_or_link.get("program_name")
            or row_or_link.get("Program Name")
            or ""
        ).strip()
        inst_val = str(
            row_or_link.get("Institution/Country")
            or row_or_link.get("institution")
            or row_or_link.get("Institution")
            or ""
        ).strip()
    else:
        link_val = str(row_or_link or "").strip()
        title_val = str(title or "").strip()
        inst_val = str(institution or "").strip()

    if _is_http_url(link_val):
        return http_client.canonicalize_url(link_val)
    return f"nolink::{title_val.lower()}::{inst_val.lower()}"


def _url_variants(url: str) -> list[str]:
    raw = (url or "").strip()
    if not raw:
        return []
    variants: list[str] = [raw]
    if not _is_http_url(raw):
        return variants

    canon = http_client.canonicalize_url(raw)
    variants.append(canon)
    try:
        parts = urllib.parse.urlsplit(canon)
        if parts.query:
            stripped = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
            variants.append(stripped)
            variants.append(http_client.canonicalize_url(stripped))
        alt_scheme = "http" if parts.scheme == "https" else "https"
        swapped = urllib.parse.urlunsplit((alt_scheme, parts.netloc, parts.path, parts.query, ""))
        variants.append(swapped)
        if parts.query:
            swapped_stripped = urllib.parse.urlunsplit((alt_scheme, parts.netloc, parts.path, "", ""))
            variants.append(swapped_stripped)
    except ValueError:
        pass
    return variants


def collect_opportunity_keys(row: Mapping[str, Any]) -> list[str]:
    """Extract all canonical, URL, title, and legacy source alias keys for an opportunity row."""
    keys: list[str] = []
    link = _clean_str(row.get("link") or row.get("Link") or row.get("url"))
    canon_url = _clean_str(row.get("canonical_url"))
    title = _clean_str(row.get("title") or row.get("Title") or row.get("program_name"))
    inst = _clean_str(row.get("institution") or row.get("Institution/Country"))
    source = _clean_str(row.get("web_source") or row.get("Web Source") or row.get("source"))
    ckey = _clean_str(row.get("canonical_key"))

    for candidate in (ckey, link, canon_url):
        if candidate:
            keys.append(candidate)
            if _is_http_url(candidate):
                keys.append(http_client.canonicalize_url(candidate))

    if title:
        keys.append(title)
        keys.append(f"catch_{title}")
        if " at " in title:
            spec, school_part = title.split(" at ", 1)
            if inst:
                keys.append(f"gss::{inst}::{spec.strip()}")
            if school_part.strip():
                keys.append(f"gss::{school_part.strip()}::{spec.strip()}")
            if link:
                keys.append(f"gss_{title}_{link}")
        elif inst and "gradschoolshopper" in source.lower():
            keys.append(f"gss::{inst}::{title}")

        if (
            "hussain" in source.lower()
            or "italy" in source.lower()
            or "italy" in inst.lower()
        ) and link:
            if inst:
                keys.append(f"Italy_Uni_{inst}_{link}")
                if inst.lower().endswith(", italy"):
                    keys.append(f"Italy_Uni_{inst[:-7].strip()}_{link}")
            if " - " in title:
                keys.append(f"Italy_Uni_{title.split(' - ', 1)[0].strip()}_{link}")

    deduped: list[str] = []
    seen: set[str] = set()
    for k in keys:
        if k and k not in seen:
            seen.add(k)
            deduped.append(k)
    return deduped


def candidate_hashes(
    url: str = "",
    program_name: str = "",
    source: str = "",
    raw_text: str = "",
    keys: Iterable[str] | None = None,
) -> list[str]:
    """Return deduplicated MD5 candidate hashes across URL, title, prefix, and legacy aliases."""
    raw_keys: list[str] = []

    if raw_text and raw_text.strip():
        raw_keys.append(raw_text.strip())

    if url and url.strip():
        raw_keys.extend(_url_variants(url))

    title = _clean_str(program_name)
    if title:
        raw_keys.append(title)
        raw_keys.append(f"catch_{title}")
        for prefix in _TITLE_PREFIXES:
            raw_keys.append(f"{prefix} {title}")
        if " at " in title and url:
            raw_keys.append(f"gss_{title}_{url.strip()}")
        if source and ("hussain" in source.lower() or "italy" in source.lower()) and url:
            if " - " in title:
                raw_keys.append(f"Italy_Uni_{title.split(' - ', 1)[0].strip()}_{url.strip()}")

    if keys is not None:
        for extra in keys:
            if extra is None:
                continue
            s = str(extra).strip()
            if s:
                raw_keys.append(s)
                if _is_http_url(s):
                    raw_keys.extend(_url_variants(s))

    hashes: list[str] = []
    seen: set[str] = set()
    for candidate in raw_keys:
        k = str(candidate or "").strip()
        if not k:
            continue
        for digest in (get_hash(k), raw_md5(k)):
            if digest not in seen:
                seen.add(digest)
                hashes.append(digest)
    return hashes
