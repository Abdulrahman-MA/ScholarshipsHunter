from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import html as html_lib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

try:
    import aiohttp

    HAS_AIOHTTP = True
except ImportError:
    HAS_AIOHTTP = False

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_TRACKING_PARAMS = frozenset({
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "yclid",
    "_ga",
    "igshid",
})

SHORTENER_DOMAINS = frozenset({
    "tinyurl.com",
    "bit.ly",
    "t.co",
    "cutt.ly",
    "rb.gy",
    "is.gd",
    "ow.ly",
    "buff.ly",
    "shorturl.at",
    "lnkd.in",
})

_NOISE_DOMAINS = frozenset({
    "whatsapp.com",
    "wa.me",
    "t.me",
    "telegram.me",
    "facebook.com",
    "fb.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "linkedin.com",
    "pinterest.com",
    "youtube.com",
    "youtu.be",
    "play.google.com",
    "apps.apple.com",
    "tiktok.com",
    "reddit.com",
})

_IGNORED_EXTERNAL_INFRA = frozenset({
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "gravatar.com",
    "s.w.org",
    "api.w.org",
    "schema.org",
    "w3.org",
    "addtoany.com",
    "sharethis.com",
    "doubleclick.net",
    "googlesyndication.com",
})

_EXCLUDED_INTERNAL_SEGMENTS = (
    "/category/",
    "/tag/",
    "/author/",
    "/page/",
    "/about",
    "/contact",
    "/privacy",
    "/press",
    "/login",
    "/wp-admin",
    "/wp-login",
    "/wp-content/",
    "/online-courses",
    "/free-ielts-courses",
    "/terms",
    "/disclaimer",
    "/cookie",
    "/feed",
    "/search",
)

_ASSET_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".pdf",
    ".css",
    ".js",
    ".ico",
    ".xml",
)

_ACADEMIC_HOST_MARKERS = (
    ".edu",
    ".ac.",
    ".gov",
    ".org",
    ".de",
    ".nl",
    ".uk",
    ".ch",
    ".it",
    ".jp",
    ".fr",
    ".se",
    ".no",
    ".eu",
)

_OFFICIAL_ANCHOR_WORDS = (
    "official",
    "apply",
    "portal",
    "website",
    "scholarship",
    "application",
    "visit",
    "program",
    "fellowship",
)


def _strip_www(host: str) -> str:
    h = (host or "").lower().split(":")[0].strip()
    if h.startswith("www."):
        return h[4:]
    return h


def _is_domain_match(host: str, domains: frozenset[str]) -> bool:
    h = (host or "").lower().split(":")[0].strip()
    if not h:
        return False
    for d in domains:
        if h == d or h.endswith("." + d):
            return True
    return False


def canonicalize_url(url: str) -> str:
    if not url or not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw

    if not parts.scheme or not parts.netloc:
        return raw

    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    if not path:
        path = "/"

    filtered_qs = sorted(
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    )
    query = urllib.parse.urlencode(filtered_qs, doseq=True)

    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def is_shortener_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw:
        return False
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    host = _strip_www(parts.netloc)
    return host in SHORTENER_DOMAINS


MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MiB safety cap per fetch


def _insecure_tls_hosts() -> frozenset[str]:
    raw = os.getenv("HUNTER_INSECURE_TLS_HOSTS", "")
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


def _allows_insecure_tls(url: str) -> bool:
    try:
        host = _strip_www(urllib.parse.urlsplit(url).netloc)
    except ValueError:
        return False
    return host in _insecure_tls_hosts()


def _check_ip_allowed(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    host: str,
    allow_loopback: bool,
) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_multicast:
        raise ValueError(f"Blocked link-local/multicast IP: {host}")
    if allow_loopback and ip.is_loopback:
        return
    if not ip.is_global:
        raise ValueError(f"Blocked non-public IP: {host}")


def validate_public_http_url(url: str, allow_loopback: bool = False) -> str:
    """Validate HTTP(S) URL and block non-HTTP schemes, non-public IPs, and cloud metadata endpoints."""
    raw = (url or "").strip()
    parts = urllib.parse.urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"Unsupported or invalid URL scheme: {url}")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError(f"Missing URL host: {url}")
    if host in ("169.254.169.254", "metadata.google.internal"):
        raise ValueError(f"Blocked metadata endpoint: {host}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _check_ip_allowed(ip, host, allow_loopback=allow_loopback)
    else:
        if not allow_loopback and host in ("localhost", "localhost.localdomain"):
            raise ValueError(f"Blocked loopback host: {host}")
        if not allow_loopback:
            try:
                infos = socket.getaddrinfo(host, None)
            except socket.gaierror:
                infos = []
            for info in infos:
                sockaddr = info[4]
                addr_str = sockaddr[0] if sockaddr else ""
                if not addr_str:
                    continue
                try:
                    resolved_ip = ipaddress.ip_address(addr_str.split("%", 1)[0])
                except ValueError:
                    continue
                _check_ip_allowed(resolved_ip, host, allow_loopback=False)
    return raw


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_loopback: bool = False) -> None:
        super().__init__()
        self._allow_loopback = bool(allow_loopback)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_public_http_url(resolved, allow_loopback=self._allow_loopback)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ssl_context_for(url: str) -> ssl.SSLContext:
    if _allows_insecure_tls(url):
        return ssl._create_unverified_context()
    return ssl.create_default_context()


async def _fetch_aiohttp(
    url: str,
    timeout: float,
    merged_headers: dict[str, str],
    allow_loopback: bool = False,
) -> tuple[str, str, int]:
    client_timeout = aiohttp.ClientTimeout(
        total=timeout,
        connect=min(float(timeout), 4.0),
    )
    max_redirects = 10
    current_url = validate_public_http_url(url, allow_loopback=allow_loopback)
    try:
        connector = aiohttp.TCPConnector(happy_eyeballs_delay=0.25)
    except TypeError:
        connector = aiohttp.TCPConnector()

    async with aiohttp.ClientSession(
        connector=connector,
        timeout=client_timeout,
        headers=merged_headers,
    ) as session:
        for hop in range(max_redirects + 1):
            req_ssl = False if _allows_insecure_tls(current_url) else True
            async with session.get(
                current_url,
                allow_redirects=False,
                ssl=req_ssl,
            ) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    if location:
                        if hop >= max_redirects:
                            raise ValueError(f"Too many redirects (>{max_redirects}) for {url}")
                        next_url = urllib.parse.urljoin(current_url, location.strip())
                        current_url = validate_public_http_url(
                            next_url, allow_loopback=allow_loopback
                        )
                        continue
                final_url = validate_public_http_url(
                    str(resp.url), allow_loopback=allow_loopback
                )
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise ValueError(
                            f"Response exceeded {MAX_RESPONSE_BYTES} bytes for {final_url}"
                        )
                    chunks.append(chunk)
                raw_bytes = b"".join(chunks)
                encoding = resp.charset or "utf-8"
                try:
                    decoded = raw_bytes.decode(encoding, errors="replace")
                except LookupError:
                    decoded = raw_bytes.decode("utf-8", errors="replace")
                return final_url, decoded, int(resp.status)
        raise ValueError(f"Too many redirects (>{max_redirects}) for {url}")


def _happy_eyeballs_create_connection(
    address: tuple[str, int],
    timeout: float = socket._GLOBAL_DEFAULT_TIMEOUT,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"getaddrinfo returned empty list for {host}:{port}")

    v4 = [info for info in infos if info[0] == socket.AF_INET]
    v6 = [info for info in infos if info[0] == socket.AF_INET6]
    other = [info for info in infos if info[0] not in (socket.AF_INET, socket.AF_INET6)]
    ordered = v4 + v6 + other

    per_addr_timeout = 3.5
    if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
        per_addr_timeout = min(3.5, max(0.5, float(timeout)))

    last_err: Exception | None = None
    for af, socktype, proto, _, sa in ordered:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            sock.settimeout(per_addr_timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(float(timeout))
            else:
                sock.settimeout(None)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    if last_err is not None:
        raise last_err
    raise OSError(f"Could not connect to {host}:{port}")


class _HappyEyeballsHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _happy_eyeballs_create_connection(
            (self.host, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()


class _HappyEyeballsHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        raw_sock = _happy_eyeballs_create_connection(
            (self.host, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self.sock = raw_sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=server_hostname)


class _HappyEyeballsHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_HappyEyeballsHTTPConnection, req)


class _HappyEyeballsHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        super().__init__(context=context)
        self._ctx = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(
            lambda host, **kw: _HappyEyeballsHTTPSConnection(
                host,
                context=self._ctx,
                **kw,
            ),
            req,
        )


def _fetch_urllib_fallback(
    url: str,
    timeout: float,
    merged_headers: dict[str, str],
    allow_loopback: bool = False,
) -> tuple[str, str, int]:
    validate_public_http_url(url, allow_loopback=allow_loopback)
    ctx = _ssl_context_for(url)
    opener = urllib.request.OpenerDirector()
    opener.add_handler(_HappyEyeballsHTTPHandler())
    opener.add_handler(_HappyEyeballsHTTPSHandler(context=ctx))
    opener.add_handler(_SafeRedirectHandler(allow_loopback=allow_loopback))
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    req = urllib.request.Request(url, headers=merged_headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_url = validate_public_http_url(resp.geturl(), allow_loopback=allow_loopback)
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw_bytes) > MAX_RESPONSE_BYTES:
                raise ValueError(f"Response exceeded {MAX_RESPONSE_BYTES} bytes for {final_url}")
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                decoded = raw_bytes.decode(charset, errors="replace")
            except LookupError:
                decoded = raw_bytes.decode("utf-8", errors="replace")
            return final_url, decoded, int(resp.status)
    except urllib.error.HTTPError as exc:
        raw_bytes = exc.read(MAX_RESPONSE_BYTES)
        charset = (exc.headers.get_content_charset() if exc.headers else None) or "utf-8"
        try:
            decoded = raw_bytes.decode(charset, errors="replace") if raw_bytes else ""
        except LookupError:
            decoded = raw_bytes.decode("utf-8", errors="replace") if raw_bytes else ""
        return exc.geturl() or url, decoded, int(exc.code)


def fetch_url(
    url: str,
    timeout: float = 20.0,
    headers: dict[str, str] | None = None,
    allow_loopback: bool = False,
) -> tuple[str, str, int]:
    url = validate_public_http_url(url, allow_loopback=allow_loopback)
    merged_headers = dict(DEFAULT_HEADERS)
    if headers:
        merged_headers.update(headers)

    if HAS_AIOHTTP:
        try:
            try:
                asyncio.get_running_loop()
                in_running_loop = True
            except RuntimeError:
                in_running_loop = False

            if in_running_loop:
                pool = ThreadPoolExecutor(max_workers=1)
                try:
                    future = pool.submit(
                        asyncio.run,
                        _fetch_aiohttp(
                            url, timeout, merged_headers, allow_loopback=allow_loopback
                        ),
                    )
                    final_url, decoded, status = future.result(timeout=timeout + 5.0)
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)
            else:
                final_url, decoded, status = asyncio.run(
                    _fetch_aiohttp(
                        url, timeout, merged_headers, allow_loopback=allow_loopback
                    )
                )

            if status not in (202, 403, 429):
                return final_url, decoded, status

            try:
                fb_url, fb_body, fb_status = _fetch_urllib_fallback(
                    url, timeout, merged_headers, allow_loopback=allow_loopback
                )
                if fb_status < 400 or fb_status != status:
                    return fb_url, fb_body, fb_status
            except ValueError:
                raise
            except Exception:
                pass
            return final_url, decoded, status
        except ValueError:
            raise
        except Exception:
            pass

    return _fetch_urllib_fallback(url, timeout, merged_headers, allow_loopback=allow_loopback)


def fetch_json(
    url: str,
    timeout: float = 25.0,
    headers: dict[str, str] | None = None,
    allow_loopback: bool = False,
) -> tuple[str, Any]:
    merged_headers = {"Accept": "application/json, text/plain, */*"}
    if headers:
        merged_headers.update(headers)
    if allow_loopback:
        final_url, body, status = fetch_url(
            url, timeout=timeout, headers=merged_headers, allow_loopback=True
        )
    else:
        final_url, body, status = fetch_url(url, timeout=timeout, headers=merged_headers)
    if status >= 400:
        raise RuntimeError(f"HTTP {status} fetching JSON from {final_url}")
    return final_url, json.loads(body.lstrip("\ufeff"))


def _rank_official_link(url: str, anchor_text: str) -> int:
    a_low = (anchor_text or "").lower()
    if any(w in a_low for w in _OFFICIAL_ANCHOR_WORDS):
        return 0
    host = urllib.parse.urlsplit(url).netloc.lower()
    if any(marker in host for marker in _ACADEMIC_HOST_MARKERS):
        return 1
    return 2


def _select_main_container(soup: BeautifulSoup):
    bodies = soup.find_all("body")
    best_body = max(bodies, key=lambda b: len(b.get_text(" ", strip=True))) if bodies else soup
    body_len = len(best_body.get_text(" ", strip=True))

    for sel in (
        ".entry-content",
        ".post-content",
        ".elementor-widget-theme-post-content",
        ".post-cont",
        ".article-content",
        ".prose",
        "main",
    ):
        matches = soup.select(sel)
        if matches:
            best = max(matches, key=lambda el: len(el.get_text(" ", strip=True)))
            if len(best.get_text(" ", strip=True)) >= 100 or body_len < 100:
                return best

    articles = [
        el
        for el in best_body.find_all("article")
        if "text-token-text-primary" not in (el.get("class") or [])
        and "disclaimer" not in " ".join(el.get("class") or []).lower()
    ]
    if len(articles) == 1:
        art = articles[0]
        art_len = len(art.get_text(" ", strip=True))
        if body_len < 500 or art_len >= 0.4 * body_len:
            return art
    return best_body


def _is_site_banner_h1(h1_tag) -> bool:
    header_parent = h1_tag.find_parent("header")
    if header_parent is None:
        return False
    return (
        header_parent.find_parent("article") is None
        and header_parent.find_parent("main") is None
    )


def _extract_title(soup: BeautifulSoup, container, title_tag_text: str) -> str:
    for h1_tag in container.find_all("h1"):
        if _is_site_banner_h1(h1_tag):
            continue
        text = h1_tag.get_text(" ", strip=True)
        if text:
            return html_lib.unescape(text)

    for h1_tag in soup.select("h1.entry-title, h1.post-title, article h1, main h1"):
        art_parent = h1_tag.find_parent("article")
        if art_parent and "disclaimer" in " ".join(art_parent.get("class") or []).lower():
            continue
        text = h1_tag.get_text(" ", strip=True)
        if text:
            return html_lib.unescape(text)

    if title_tag_text:
        return title_tag_text

    for h1_tag in soup.find_all("h1"):
        if not _is_site_banner_h1(h1_tag):
            text = h1_tag.get_text(" ", strip=True)
            if text:
                return html_lib.unescape(text)

    any_h1 = soup.find("h1")
    if any_h1 and any_h1.get_text(" ", strip=True):
        return html_lib.unescape(any_h1.get_text(" ", strip=True))
    return ""


def extract_article_content_and_links(html_str: str, base_url: str) -> dict[str, Any]:
    if not html_str:
        return {
            "title": "",
            "text": "",
            "official_links": [],
            "internal_scholarship_links": [],
        }

    soup = BeautifulSoup(html_str, "html.parser")

    title_tag = soup.find("title")
    title_tag_text = html_lib.unescape(title_tag.get_text(" ", strip=True)) if title_tag else ""

    for tag in soup(["script", "style", "noscript", "nav", "footer"]):
        tag.decompose()

    container = _select_main_container(soup)
    title = _extract_title(soup, container, title_tag_text)

    base_canon = canonicalize_url(base_url)
    base_host = _strip_www(urllib.parse.urlsplit(base_canon).netloc)

    internal_links: list[str] = []
    seen_internal: set[str] = set()
    external_candidates: list[tuple[int, int, str]] = []
    seen_external: set[str] = set()

    for idx, anchor in enumerate(container.find_all("a", href=True)):
        raw_href = str(anchor.get("href", "")).strip()
        if not raw_href:
            continue
        low_href = raw_href.lower()
        if (
            low_href.startswith("#")
            or low_href.startswith("mailto:")
            or low_href.startswith("javascript:")
            or low_href.startswith("tel:")
            or "/cdn-cgi/" in low_href
        ):
            continue

        resolved = urllib.parse.urljoin(base_url, raw_href)
        canon = canonicalize_url(resolved)
        if not canon or not canon.lower().startswith(("http://", "https://")):
            continue

        parsed = urllib.parse.urlsplit(canon)
        if "/cdn-cgi/" in parsed.path.lower():
            continue

        host = _strip_www(parsed.netloc)
        if _is_domain_match(host, _NOISE_DOMAINS):
            continue

        if base_host and host == base_host:
            path_low = parsed.path.lower()
            if path_low in ("", "/") or canon == base_canon:
                continue
            if any(seg in path_low for seg in _EXCLUDED_INTERNAL_SEGMENTS):
                continue
            if path_low.endswith(_ASSET_EXTENSIONS):
                continue
            if canon not in seen_internal:
                seen_internal.add(canon)
                internal_links.append(canon)
        else:
            if _is_domain_match(host, _IGNORED_EXTERNAL_INFRA):
                continue
            if parsed.path.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".css", ".js")):
                continue
            if canon not in seen_external:
                seen_external.add(canon)
                rank = _rank_official_link(canon, anchor.get_text(" ", strip=True))
                external_candidates.append((rank, idx, canon))

    external_candidates.sort(key=lambda item: (item[0], item[1]))
    official_links = [item[2] for item in external_candidates]

    raw_text = container.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_text.splitlines()]
    cleaned_lines = [ln for ln in lines if ln]
    clean_text = "\n".join(cleaned_lines)
    clean_text = re.sub(r"\n{3,}", "\n\n", clean_text).strip()

    if official_links:
        top_links = "\n".join(official_links[:8])
        if clean_text:
            clean_text = f"{clean_text}\n\n[Official & External Links]:\n{top_links}"
        else:
            clean_text = f"[Official & External Links]:\n{top_links}"

    return {
        "title": title,
        "text": clean_text,
        "official_links": official_links,
        "internal_scholarship_links": internal_links,
    }
