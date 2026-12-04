"""Semantic embedding index, search, and near-duplicate detection (Phase 4 D1).

Implements a DuckDB + Parquet vector index (`embeddings.parquet`) using
deterministic pure-Python local semantic embeddings (subword n-grams, TF
weighting, signed blake2b feature hashing, and curated academic/scholarship
synonym expansion) as well as optional Ollama and Gemini embedders.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.analytics.build_marts import resolve_lake_dir
from src.store.migrate import resolve_db_path

DEFAULT_MODEL_ID = "local-tfidf-ngram-v1"
DEFAULT_DIM = 256
EMBEDDINGS_FILENAME = "embeddings.parquet"
EMBEDDINGS_MANIFEST_FILENAME = "embeddings.manifest.json"

SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "fully funded",
        "full funding",
        "full scholarship",
        "full tuition",
        "stipend",
        "living allowance",
        "airfare",
        "travel grant",
    ),
    ("master", "masters", "msc", "graduate", "postgraduate"),
    ("phd", "doctoral", "doctorate"),
    (
        "theoretical physics",
        "high energy physics",
        "hep",
        "particle physics",
        "astrophysics",
        "cosmology",
        "quantum physics",
        "plasma physics",
        "computational physics",
    ),
    (
        "internship",
        "summer school",
        "research placement",
        "summer student",
        "fellowship",
        "visiting research",
    ),
    (
        "international",
        "non-eu",
        "global",
        "all nationalities",
        "developing countries",
        "egypt",
    ),
    ("deadline", "closing date", "due date", "application close"),
    (
        "computer science",
        "informatics",
        "artificial intelligence",
        "machine learning",
        "data science",
    ),
)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "will",
        "with",
    }
)


def _normalize_text(text: str) -> str:
    """Normalize text for deterministic tokenization and synonym matching."""
    if not text:
        return ""
    lowered = text.lower()
    lowered = re.sub(r"\bph\.?d\.?\b", " phd ", lowered)
    lowered = re.sub(r"\bm\.?sc\.?\b", " msc ", lowered)
    lowered = re.sub(r"['’]s\b", "s", lowered)
    cleaned = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(cleaned.split())


def _compile_synonym_patterns() -> tuple[tuple[str, tuple[re.Pattern[str], ...]], ...]:
    compiled: list[tuple[str, tuple[re.Pattern[str], ...]]] = []
    for idx, group in enumerate(SYNONYM_GROUPS):
        patterns: list[re.Pattern[str]] = []
        for phrase in group:
            norm_phrase = _normalize_text(phrase)
            if norm_phrase:
                patterns.append(re.compile(rf"(?<!\w){re.escape(norm_phrase)}(?!\w)"))
        compiled.append((f"concept::{idx}", tuple(patterns)))
    return tuple(compiled)


_SYNONYM_PATTERNS = _compile_synonym_patterns()


def _l2_normalize(vec: Sequence[float]) -> list[float]:
    """L2-normalize a vector into float32-compatible Python floats."""
    norm_sq = sum(float(v) * float(v) for v in vec)
    if norm_sq <= 0.0:
        return [0.0 for _ in vec]
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return [float(v) * inv_norm for v in vec]


def _hash_feature(feature: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest, "little")
    bucket = val % dim
    sign = 1.0 if ((val >> 63) & 1) == 0 else -1.0
    return bucket, sign


class LocalSemanticEmbedder:
    """Deterministic pure-Python dense embedder via feature hashing & synonyms."""

    backend: str = "local"

    def __init__(
        self,
        model_id: str = DEFAULT_MODEL_ID,
        dim: int = DEFAULT_DIM,
    ) -> None:
        if dim <= 0:
            raise ValueError(f"dim must be positive, got {dim}")
        self.model_id = model_id or DEFAULT_MODEL_ID
        self.dim = int(dim)

    def embed_text(self, text: str) -> list[float]:
        """Embed a single text string into an L2-normalized fixed-size vector."""
        norm_text = _normalize_text(text)
        if not norm_text:
            return [0.0] * self.dim

        vec = [0.0] * self.dim

        # 1. Canonical synonym concept tokens (3.0x weight)
        for concept_token, patterns in _SYNONYM_PATTERNS:
            hits = 0
            for pat in patterns:
                hits += len(pat.findall(norm_text))
            if hits > 0:
                weight = 3.0 * (1.0 + math.log(hits))
                idx, sign = _hash_feature(concept_token, self.dim)
                vec[idx] += sign * weight

        # 2. Word unigrams (2.0x weight)
        words = [w for w in norm_text.split() if len(w) >= 2 and w not in _STOPWORDS]
        if not words:
            words = norm_text.split()

        uni_counts = Counter(words)
        for tok, count in uni_counts.items():
            weight = 2.0 * (1.0 + math.log(count))
            idx, sign = _hash_feature(f"uni::{tok}", self.dim)
            vec[idx] += sign * weight

        # 3. Word bigrams (1.5x weight)
        if len(words) >= 2:
            bi_counts = Counter(f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1))
            for bg, count in bi_counts.items():
                weight = 1.5 * (1.0 + math.log(count))
                idx, sign = _hash_feature(f"bi::{bg}", self.dim)
                vec[idx] += sign * weight

        # 4. Character 4-grams (0.7x weight)
        c4_counts: Counter[str] = Counter()
        for tok in words:
            if len(tok) < 3:
                continue
            padded = f"<{tok}>"
            for i in range(len(padded) - 3):
                c4_counts[padded[i : i + 4]] += 1
        for gram, count in c4_counts.items():
            weight = 0.7 * (1.0 + math.log(count))
            idx, sign = _hash_feature(f"c4::{gram}", self.dim)
            vec[idx] += sign * weight

        return _l2_normalize(vec)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of texts."""
        return [self.embed_text(t) for t in texts]


def _call_injected_embed_fn(
    embed_fn: Callable[[Any], Any],
    texts: Sequence[str],
) -> list[list[float]]:
    """Invoke a test-injected embed_fn accepting either str or list[str]."""
    if not texts:
        return []
    try:
        batch_res = embed_fn(list(texts))
        if (
            isinstance(batch_res, (list, tuple))
            and len(batch_res) == len(texts)
            and isinstance(batch_res[0], (list, tuple))
        ):
            return [_l2_normalize([float(x) for x in row]) for row in batch_res]
    except TypeError:
        pass
    out: list[list[float]] = []
    for text in texts:
        single_res = embed_fn(text)
        if (
            isinstance(single_res, (list, tuple))
            and single_res
            and isinstance(single_res[0], (list, tuple))
        ):
            single_res = single_res[0]
        out.append(_l2_normalize([float(x) for x in single_res]))
    return out


def _validate_http_url(url: str) -> str:
    """Ensure outbound urllib requests only use http or https schemes."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid HTTP URL scheme: {parsed.scheme!r}")
    return url


class OllamaEmbedder:
    """Embedding client backed by a local Ollama HTTP server or injected function."""

    backend: str = "ollama"

    def __init__(
        self,
        model_id: str = "nomic-embed-text",
        endpoint: str | None = None,
        embed_fn: Callable[[Any], Any] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.model_id = model_id or "nomic-embed-text"
        base = endpoint or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
        self.endpoint = base.rstrip("/")
        self.embed_fn = embed_fn
        self.timeout = float(timeout)
        self.dim: int | None = None

    def embed_text(self, text: str) -> list[float]:
        """Embed a single text string using Ollama."""
        if self.embed_fn is not None:
            vec = _call_injected_embed_fn(self.embed_fn, [text])[0]
            self.dim = len(vec)
            return vec

        url = _validate_http_url(f"{self.endpoint}/api/embeddings")
        payload = json.dumps({"model": self.model_id, "prompt": text}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Ollama embedding request failed: {exc}") from exc

        raw_vec = body.get("embedding")
        if not isinstance(raw_vec, list) or not raw_vec:
            raise RuntimeError(f"Ollama returned invalid embedding payload: {body}")
        vec = _l2_normalize([float(x) for x in raw_vec])
        self.dim = len(vec)
        return vec

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of texts using Ollama."""
        if not texts:
            return []
        if self.embed_fn is not None:
            vecs = _call_injected_embed_fn(self.embed_fn, texts)
            if vecs:
                self.dim = len(vecs[0])
            return vecs
        return [self.embed_text(t) for t in texts]


class GeminiEmbedder:
    """Embedding client backed by Google Gemini Embeddings API or injected function."""

    backend: str = "gemini"

    def __init__(
        self,
        model_id: str = "text-embedding-004",
        api_key: str | None = None,
        embed_fn: Callable[[Any], Any] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.model_id = model_id or "text-embedding-004"
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.embed_fn = embed_fn
        self.timeout = float(timeout)
        self.dim: int | None = None

    def embed_text(self, text: str) -> list[float]:
        """Embed a single text string using Gemini."""
        if self.embed_fn is not None:
            vec = _call_injected_embed_fn(self.embed_fn, [text])[0]
            self.dim = len(vec)
            return vec

        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY or GOOGLE_API_KEY must be set for GeminiEmbedder.")

        model_path = self.model_id if self.model_id.startswith("models/") else f"models/{self.model_id}"
        url = _validate_http_url(
            f"https://generativelanguage.googleapis.com/v1beta/{model_path}:embedContent"
        )
        payload = json.dumps({"content": {"parts": [{"text": text}]}}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            err_msg = str(exc).replace(self.api_key, "[REDACTED]")
            raise RuntimeError(f"Gemini embedding request failed: {err_msg}") from exc

        raw_vec = (body.get("embedding") or {}).get("values")
        if not isinstance(raw_vec, list) or not raw_vec:
            raise RuntimeError(f"Gemini returned invalid embedding payload: {body}")
        vec = _l2_normalize([float(x) for x in raw_vec])
        self.dim = len(vec)
        return vec

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of texts using Gemini."""
        if not texts:
            return []
        if self.embed_fn is not None:
            vecs = _call_injected_embed_fn(self.embed_fn, texts)
            if vecs:
                self.dim = len(vecs[0])
            return vecs
        return [self.embed_text(t) for t in texts]


def get_embedder(
    model_id: str | None = None,
    backend: str = "local",
    dim: int = DEFAULT_DIM,
    embed_fn: Callable[[Any], Any] | None = None,
) -> LocalSemanticEmbedder | OllamaEmbedder | GeminiEmbedder:
    """Factory returning the configured embedder backend."""
    normalized_backend = (backend or "local").strip().lower()
    if normalized_backend == "local":
        return LocalSemanticEmbedder(model_id=model_id or DEFAULT_MODEL_ID, dim=dim)
    if normalized_backend == "ollama":
        return OllamaEmbedder(model_id=model_id or "nomic-embed-text", embed_fn=embed_fn)
    if normalized_backend == "gemini":
        return GeminiEmbedder(model_id=model_id or "text-embedding-004", embed_fn=embed_fn)
    raise ValueError(f"Unsupported embedding backend: {backend}")


def _embeddings_schema(dim: int) -> pa.Schema:
    return pa.schema(
        [
            ("item_id", pa.string()),
            ("item_type", pa.string()),
            ("canonical_key", pa.string()),
            ("title", pa.string()),
            ("source", pa.string()),
            ("text_hash", pa.string()),
            ("model_id", pa.string()),
            ("embedded_at", pa.string()),
            ("embedding", pa.list_(pa.float32(), dim)),
        ]
    )


def _infer_embedder_backend(embedder: Any, fallback: str = "local") -> str:
    explicit = getattr(embedder, "backend", None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()
    if isinstance(embedder, OllamaEmbedder):
        return "ollama"
    if isinstance(embedder, GeminiEmbedder):
        return "gemini"
    if isinstance(embedder, LocalSemanticEmbedder):
        return "local"
    return (fallback or "local").strip().lower()


def _write_parquet_atomic(table: pa.Table, final_path: Path) -> None:
    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(final_path.parent),
            prefix=f".{final_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
        pq.write_table(table, tmp_path)
        os.replace(tmp_path, final_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _write_json_atomic(payload: dict[str, Any], final_path: Path) -> None:
    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(final_path.parent),
            prefix=f".{final_path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(json.dumps(payload, indent=2, ensure_ascii=False))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, final_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON;")
    return conn


def _pick_col(cols: set[str], candidates: Sequence[str], alias: str) -> str:
    """Select the first available non-empty column from candidates, aliased as `alias`."""
    present = [c for c in candidates if c in cols]
    if not present:
        return f"'' AS {alias}"
    if len(present) == 1:
        col = present[0]
        return col if col == alias else f"{col} AS {alias}"
    exprs = [f"NULLIF(TRIM(CAST({c} AS TEXT)), '')" for c in present]
    return f"COALESCE({', '.join(exprs)}, '') AS {alias}"


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    if exists is None:
        return set()
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _join_nonempty(parts: Sequence[Any]) -> str:
    cleaned = [str(p).strip() for p in parts if p is not None and str(p).strip()]
    return " | ".join(cleaned)


def _collect_records_from_db(
    db_file: Path,
    include_raw_documents: bool,
    include_profiles: bool,
) -> list[dict[str, str]]:
    if not db_file.exists():
        return []

    records: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    conn = _connect_readonly(db_file)
    try:
        opp_cols = _table_columns(conn, "opportunities")
        if opp_cols:
            wanted = [
                "id",
                "canonical_key",
                "title",
                "opp_type",
                "fields",
                "funding",
                "institution",
                "deadline",
                "web_source",
                "category",
                "ai_rationale",
                "notes",
            ]
            select_exprs = [
                c if c in opp_cols else f"'' AS {c}"
                for c in wanted
            ]
            rows = conn.execute(f"SELECT {', '.join(select_exprs)} FROM opportunities").fetchall()
            for row in rows:
                ckey = str(row["canonical_key"] or "").strip() or str(row["id"] or "").strip()
                item_id = f"opp::{ckey}"
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                title = str(row["title"] or "").strip()
                source = str(row["web_source"] or "").strip()
                text = _join_nonempty(
                    [
                        title,
                        row["opp_type"],
                        row["fields"],
                        row["funding"],
                        row["institution"],
                        row["deadline"],
                        row["category"],
                        row["ai_rationale"],
                        row["notes"],
                        source,
                    ]
                )
                records.append(
                    {
                        "item_id": item_id,
                        "item_type": "opportunity",
                        "canonical_key": ckey,
                        "title": title,
                        "source": source,
                        "text": text,
                    }
                )

        if include_raw_documents:
            raw_cols = _table_columns(conn, "raw_documents")
            if raw_cols:
                wanted = ["id", "canonical_key", "source_key", "url", "raw_text"]
                select_exprs = [
                    c if c in raw_cols else f"'' AS {c}"
                    for c in wanted
                ]
                rows = conn.execute(f"SELECT {', '.join(select_exprs)} FROM raw_documents").fetchall()
                for row in rows:
                    row_id = str(row["id"] or "").strip()
                    item_id = f"raw::{row_id}"
                    if item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)
                    ckey = str(row["canonical_key"] or "").strip()
                    url = str(row["url"] or "").strip()
                    source = str(row["source_key"] or "").strip()
                    raw_text = str(row["raw_text"] or "").strip()[:4000]
                    title = url or ckey or item_id
                    text = _join_nonempty([title, source, raw_text])
                    records.append(
                        {
                            "item_id": item_id,
                            "item_type": "raw_document",
                            "canonical_key": ckey,
                            "title": title,
                            "source": source,
                            "text": text,
                        }
                    )

        if include_profiles:
            prof_cols = _table_columns(conn, "profiles")
            if prof_cols:
                select_exprs = [
                    _pick_col(prof_cols, ("profile_id", "id"), "id"),
                    _pick_col(prof_cols, ("name",), "name"),
                    _pick_col(prof_cols, ("profile_text",), "profile_text"),
                    _pick_col(prof_cols, ("constraints_json",), "constraints_json"),
                ]
                rows = conn.execute(f"SELECT {', '.join(select_exprs)} FROM profiles").fetchall()
                for row in rows:
                    row_id = str(row["id"] or "").strip()
                    item_id = f"profile::{row_id}"
                    if item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)
                    name = str(row["name"] or "").strip() or item_id
                    text = _join_nonempty([name, row["profile_text"], row["constraints_json"]])
                    records.append(
                        {
                            "item_id": item_id,
                            "item_type": "profile",
                            "canonical_key": "",
                            "title": name,
                            "source": "profile",
                            "text": text,
                        }
                    )
    finally:
        conn.close()

    return records


def build_embedding_index(
    db_path: str | None = None,
    lake_dir: str | Path | None = None,
    model_id: str | None = None,
    include_raw_documents: bool = True,
    include_profiles: bool = True,
    embedder: Any = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Build `embeddings.parquet` and `embeddings.manifest.json` from read-only SQLite."""
    resolved_db = Path(resolve_db_path(db_path))
    target_lake = resolve_lake_dir(lake_dir)
    target_lake.mkdir(parents=True, exist_ok=True)

    if embedder is not None:
        active_embedder = embedder
        effective_backend = (
            backend.strip().lower()
            if isinstance(backend, str) and backend.strip()
            else _infer_embedder_backend(active_embedder)
        )
    else:
        effective_backend = (backend or "local").strip().lower() or "local"
        active_embedder = get_embedder(model_id=model_id, backend=effective_backend)
    effective_model_id = str(getattr(active_embedder, "model_id", None) or model_id or DEFAULT_MODEL_ID)

    records = _collect_records_from_db(
        resolved_db,
        include_raw_documents=include_raw_documents,
        include_profiles=include_profiles,
    )

    built_at = dt.datetime.now(dt.timezone.utc).isoformat()
    counts_by_type: dict[str, int] = {}
    vectors: list[list[float]] = []

    if records:
        texts = [rec["text"] for rec in records]
        embed_texts = getattr(active_embedder, "embed_texts", None)
        if callable(embed_texts):
            vectors = list(embed_texts(texts))
        else:
            vectors = [active_embedder.embed_text(t) for t in texts]

    dim_attr = getattr(active_embedder, "dim", None)
    dim = int(len(vectors[0])) if vectors else int(dim_attr or DEFAULT_DIM)

    py_rows: list[dict[str, Any]] = []
    for rec, vec in zip(records, vectors):
        item_type = rec["item_type"]
        counts_by_type[item_type] = counts_by_type.get(item_type, 0) + 1
        text_hash = hashlib.sha256(rec["text"].encode("utf-8")).hexdigest()[:16]
        py_rows.append(
            {
                "item_id": rec["item_id"],
                "item_type": item_type,
                "canonical_key": rec["canonical_key"],
                "title": rec["title"],
                "source": rec["source"],
                "text_hash": text_hash,
                "model_id": effective_model_id,
                "embedded_at": built_at,
                "embedding": [float(x) for x in vec],
            }
        )

    schema = _embeddings_schema(dim)
    pa_table = pa.Table.from_pylist(py_rows, schema=schema)

    parquet_path = target_lake / EMBEDDINGS_FILENAME
    manifest_path = target_lake / EMBEDDINGS_MANIFEST_FILENAME
    _write_parquet_atomic(pa_table, parquet_path)

    manifest: dict[str, Any] = {
        "backend": effective_backend,
        "model_id": effective_model_id,
        "dim": dim,
        "total_indexed": pa_table.num_rows,
        "counts_by_type": counts_by_type,
        "built_at": built_at,
        "parquet_path": str(parquet_path),
        "manifest_path": str(manifest_path),
    }
    _write_json_atomic(manifest, manifest_path)
    return manifest


def _load_manifest(target_lake: Path) -> dict[str, Any]:
    manifest_path = target_lake / EMBEDDINGS_MANIFEST_FILENAME
    if not manifest_path.exists():
        return {}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _infer_parquet_dim(con: duckdb.DuckDBPyConnection, parquet_path: Path, default_dim: int = DEFAULT_DIM) -> int:
    row = con.execute(
        "SELECT max(len(embedding)) FROM read_parquet(?)",
        [str(parquet_path)],
    ).fetchone()
    if row and row[0] is not None and int(row[0]) > 0:
        return int(row[0])
    return default_dim


def semantic_search(
    query: str,
    lake_dir: str | Path | None = None,
    item_types: list[str] | None = None,
    top_k: int = 10,
    model_id: str | None = None,
    embedder: Any = None,
    backend: str | None = None,
) -> list[dict[str, Any]]:
    """Query `embeddings.parquet` using DuckDB cosine similarity."""
    target_lake = resolve_lake_dir(lake_dir)
    parquet_path = target_lake / EMBEDDINGS_FILENAME
    if not parquet_path.exists():
        raise FileNotFoundError(f"Embeddings index not found: {parquet_path}")

    if top_k <= 0 or not (query or "").strip():
        return []

    manifest = _load_manifest(target_lake)
    manifest_dim = manifest.get("dim")
    manifest_model = manifest.get("model_id")
    manifest_backend = manifest.get("backend")
    effective_backend = str(backend or manifest_backend or "local").strip().lower() or "local"

    con = duckdb.connect(":memory:")
    try:
        dim = int(manifest_dim) if manifest_dim else _infer_parquet_dim(con, parquet_path)
        active_embedder = embedder or get_embedder(
            model_id=model_id or manifest_model or DEFAULT_MODEL_ID,
            backend=effective_backend,
            dim=dim,
        )
        query_vec = [float(x) for x in active_embedder.embed_text(query)]
        if len(query_vec) != dim:
            raise ValueError(
                f"Query embedding dimension {len(query_vec)} does not match index dimension {dim}."
            )

        clean_types = [t.strip() for t in (item_types or []) if t and t.strip()]
        params: list[Any] = [query_vec, str(parquet_path)]
        where_clause = ""
        if clean_types:
            placeholders = ", ".join("?" for _ in clean_types)
            where_clause = f"WHERE item_type IN ({placeholders})"
            params.extend(clean_types)
        params.append(int(top_k))

        sql = f"""
            SELECT
                CASE
                    WHEN isnan(raw_sim) OR raw_sim IS NULL THEN 0.0
                    ELSE CAST(raw_sim AS DOUBLE)
                END AS similarity,
                item_type,
                item_id,
                canonical_key,
                title,
                source,
                model_id
            FROM (
                SELECT
                    array_cosine_similarity(
                        CAST(embedding AS FLOAT[{dim}]),
                        CAST(? AS FLOAT[{dim}])
                    ) AS raw_sim,
                    item_type,
                    item_id,
                    canonical_key,
                    title,
                    source,
                    model_id
                FROM read_parquet(?)
                {where_clause}
            ) ranked
            ORDER BY similarity DESC, item_id ASC
            LIMIT ?
        """
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()

    return [
        {
            "similarity": float(row[0]),
            "item_type": str(row[1]),
            "item_id": str(row[2]),
            "canonical_key": str(row[3]),
            "title": str(row[4]),
            "source": str(row[5]),
            "model_id": str(row[6]),
        }
        for row in rows
    ]


def find_near_duplicates(
    lake_dir: str | Path | None = None,
    threshold: float = 0.88,
    max_pairs: int = 100,
    cross_source_only: bool = False,
) -> list[dict[str, Any]]:
    """Find near-duplicate opportunities strictly read-only via DuckDB self-join."""
    target_lake = resolve_lake_dir(lake_dir)
    parquet_path = target_lake / EMBEDDINGS_FILENAME
    if not parquet_path.exists():
        raise FileNotFoundError(f"Embeddings index not found: {parquet_path}")

    if max_pairs <= 0:
        return []

    manifest = _load_manifest(target_lake)
    con = duckdb.connect(":memory:")
    try:
        dim = int(manifest["dim"]) if manifest.get("dim") else _infer_parquet_dim(con, parquet_path)
        source_filter = "AND a.source <> b.source" if cross_source_only else ""
        sql = f"""
            WITH opps AS (
                SELECT
                    canonical_key,
                    title,
                    source,
                    CAST(embedding AS FLOAT[{dim}]) AS vec
                FROM read_parquet(?)
                WHERE item_type = 'opportunity'
                  AND canonical_key IS NOT NULL
                  AND canonical_key <> ''
            ),
            scored AS (
                SELECT
                    a.canonical_key AS key_a,
                    b.canonical_key AS key_b,
                    a.title AS title_a,
                    b.title AS title_b,
                    a.source AS source_a,
                    b.source AS source_b,
                    array_cosine_similarity(a.vec, b.vec) AS similarity
                FROM opps a
                JOIN opps b
                  ON a.canonical_key < b.canonical_key
                  {source_filter}
            )
            SELECT
                key_a,
                key_b,
                title_a,
                title_b,
                source_a,
                source_b,
                CAST(similarity AS DOUBLE) AS similarity
            FROM scored
            WHERE similarity IS NOT NULL
              AND NOT isnan(similarity)
              AND similarity >= ?
            ORDER BY similarity DESC, key_a ASC, key_b ASC
            LIMIT ?
        """
        rows = con.execute(sql, [str(parquet_path), float(threshold), int(max_pairs)]).fetchall()
    finally:
        con.close()

    return [
        {
            "key_a": str(row[0]),
            "key_b": str(row[1]),
            "title_a": str(row[2]),
            "title_b": str(row[3]),
            "source_a": str(row[4]),
            "source_b": str(row[5]),
            "similarity": float(row[6]),
        }
        for row in rows
    ]


def render_near_duplicate_report(
    pairs: list[dict[str, Any]],
    stats: dict[str, Any] | None = None,
) -> str:
    """Render a human-readable Markdown report of near-duplicate opportunity pairs."""
    lines: list[str] = ["# Near-Duplicate Opportunities Report", ""]
    if stats:
        lines.append("## Summary")
        for key, value in stats.items():
            lines.append(f"- **{key}**: {value}")
        lines.append("")

    lines.append(f"Detected **{len(pairs)}** near-duplicate pair(s).")
    lines.append("")

    if not pairs:
        lines.append("No near-duplicate pairs found above threshold.")
        return "\n".join(lines)

    lines.append("| Similarity | Key A | Source A | Title A | Key B | Source B | Title B |")
    lines.append("|---:|---|---|---|---|---|---|")
    for pair in pairs:
        sim = f"{float(pair.get('similarity', 0.0)):.4f}"
        key_a = str(pair.get("key_a", "")).replace("|", "\\|")
        source_a = str(pair.get("source_a", "")).replace("|", "\\|")
        title_a = str(pair.get("title_a", "")).replace("|", "\\|")
        key_b = str(pair.get("key_b", "")).replace("|", "\\|")
        source_b = str(pair.get("source_b", "")).replace("|", "\\|")
        title_b = str(pair.get("title_b", "")).replace("|", "\\|")
        lines.append(
            f"| {sim} | `{key_a}` | {source_a} | {title_a} | `{key_b}` | {source_b} | {title_b} |"
        )
    return "\n".join(lines)
