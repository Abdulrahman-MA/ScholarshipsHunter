"""Stage 2: Short-text webpage hydration for backlog messages."""

from __future__ import annotations

import inspect
import re
from typing import Any, Callable

from src.core import http_client

_URL_RE = re.compile(r'https?://[^\s<>"]+|www\.[^\s<>"]+')


def _call_fetch(fetch_fn: Callable[..., Any], url: str) -> tuple[str, str, int]:
    try:
        sig = inspect.signature(fetch_fn)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_varkw or "timeout" in params:
            return fetch_fn(url, timeout=20.0)
        return fetch_fn(url)
    except (TypeError, ValueError):
        return fetch_fn(url, timeout=20.0)


def hydrate_message(
    msg: dict[str, Any],
    fetch_fn: Callable[..., Any] | None = None,
    extract_fn: Callable[..., Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Hydrate short backlog messages (<75 words) by fetching and extracting the target webpage."""
    updated = dict(msg)
    text = str(updated.get("text") or "")

    if len(text.split()) >= 75:
        updated["deep_checked"] = "Yes"
        return text, updated

    eval_text = text
    target_url = str(updated.get("link") or "").strip()
    if not target_url.startswith(("http://", "https://")):
        urls = _URL_RE.findall(text)
        if urls:
            target_url = urls[0].rstrip(".,;:)")
            if target_url.startswith("www."):
                target_url = f"https://{target_url}"

    if target_url.startswith(("http://", "https://")):
        active_fetch = fetch_fn or http_client.fetch_url
        active_extract = extract_fn or http_client.extract_article_content_and_links
        try:
            final_url, html_str, status = _call_fetch(active_fetch, target_url)
            if status < 400 and html_str:
                extracted = active_extract(html_str, final_url)
                extracted_text = str((extracted or {}).get("text", "") or "")
                if len(extracted_text) > 200:
                    print(
                        f"  -> Hydrated full webpage text ({len(extracted_text[:10000])} chars) from {final_url}."
                    )
                    eval_text = f"{text}\n\n[Full Webpage Text from {final_url}]:\n{extracted_text[:10000]}"
                    updated["deep_checked"] = "Yes"
                    official_links = (extracted or {}).get("official_links") or []
                    if official_links and not updated.get("official_link"):
                        updated["official_link"] = official_links[0]
                    if final_url and final_url != target_url:
                        extras = list(updated.get("extra_hashes") or [])
                        if final_url not in extras:
                            extras.append(final_url)
                            updated["extra_hashes"] = extras
        except Exception:
            pass

    return eval_text, updated
