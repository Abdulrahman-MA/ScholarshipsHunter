"""Atomic leased SQLite ingest queue built on the canonical schema."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from typing import Any

from src.core import config
from src.core import http_client
from src.store import identity
from src.store import migrate

_UTC_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _format_utc(ts: dt.datetime | None = None) -> str:
    val = ts if ts is not None else dt.datetime.now(dt.timezone.utc)
    if val.tzinfo is None:
        val = val.replace(tzinfo=dt.timezone.utc)
    else:
        val = val.astimezone(dt.timezone.utc)
    return val.strftime(_UTC_FMT)


def _parse_utc(raw: str | None) -> dt.datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _normalize_legacy_lease_timestamps(conn: sqlite3.Connection) -> None:
    """Normalize any legacy ISO-8601 lease timestamps to fixed-width UTC Z strings."""
    legacy_rows = conn.execute(
        """
        SELECT id, leased_at, lease_expires_at
        FROM ingest_queue
        WHERE status = 'leased'
          AND (
              (lease_expires_at IS NOT NULL AND (length(lease_expires_at) != 27 OR substr(lease_expires_at, 27, 1) != 'Z'))
              OR (leased_at IS NOT NULL AND (length(leased_at) != 27 OR substr(leased_at, 27, 1) != 'Z'))
          )
        """
    ).fetchall()
    for row in legacy_rows:
        new_leased = row["leased_at"]
        new_expires = row["lease_expires_at"]
        changed = False
        if new_leased:
            parsed = _parse_utc(str(new_leased))
            if parsed is not None:
                formatted = _format_utc(parsed)
                if formatted != new_leased:
                    new_leased = formatted
                    changed = True
        if new_expires:
            parsed = _parse_utc(str(new_expires))
            if parsed is not None:
                formatted = _format_utc(parsed)
                if formatted != new_expires:
                    new_expires = formatted
                    changed = True
        if changed:
            conn.execute(
                "UPDATE ingest_queue SET leased_at = ?, lease_expires_at = ? WHERE id = ?",
                (new_leased, new_expires, row["id"]),
            )


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    path = migrate.resolve_db_path(db_path)
    migrate.apply_migrations(path)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def _hash_status(conn: sqlite3.Connection, hashes: list[str]) -> str | None:
    if not hashes:
        return None
    chunk_size = 400
    for i in range(0, len(hashes), chunk_size):
        chunk = hashes[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        if conn.execute(
            f"SELECT 1 FROM suppressed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
            chunk,
        ).fetchone() is not None:
            return "suppressed"
    for i in range(0, len(hashes), chunk_size):
        chunk = hashes[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        if conn.execute(
            f"SELECT 1 FROM processed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
            chunk,
        ).fetchone() is not None:
            return "processed"
    return None


def _extract_item_fields(item: dict[str, Any]) -> dict[str, str]:
    url = str(
        item.get("url")
        or item.get("link")
        or item.get("Link")
        or item.get("canonical_url")
        or ""
    ).strip()
    title = str(
        item.get("title")
        or item.get("Title")
        or item.get("program_name")
        or item.get("Program Name")
        or ""
    ).strip()
    inst = str(
        item.get("institution")
        or item.get("Institution/Country")
        or item.get("Institution")
        or ""
    ).strip()
    source = str(
        item.get("source")
        or item.get("source_key")
        or item.get("web_source")
        or item.get("Web Source")
        or ""
    ).strip()
    raw_text = str(item.get("text") or item.get("raw_text") or "").strip()

    ckey = str(item.get("canonical_key") or "").strip() or identity.canonical_key_for_row(
        url, title, inst
    )
    if (not ckey or ckey == "nolink::::") and raw_text:
        ckey = f"text::{identity.raw_md5(raw_text)}"

    canon_url = (
        http_client.canonicalize_url(url)
        if url.lower().startswith(("http://", "https://"))
        else ""
    )
    item_hash = str(item.get("item_hash") or "").strip() or identity.get_hash(
        url or ckey or raw_text or item
    )
    return {
        "canonical_key": ckey,
        "item_hash": item_hash,
        "url": url,
        "canonical_url": canon_url,
        "title": title,
        "source": source,
        "raw_text": raw_text,
    }


def enqueue_items(items: list[dict[str, Any]], db_path: str | None = None) -> dict[str, int]:
    """Enqueue items into ingest_queue, skipping suppressed, processed, and duplicate rows."""
    stats = {"enqueued": 0, "duplicates_skipped": 0, "suppressed_skipped": 0}
    if not items:
        return stats

    conn = _connect(db_path)
    now_iso = _format_utc()
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in items:
            if not isinstance(item, dict):
                continue
            fields = _extract_item_fields(item)
            ckey = fields["canonical_key"]
            if not ckey or ckey == "nolink::::":
                continue

            hashes = identity.candidate_hashes(
                url=fields["url"],
                program_name=fields["title"],
                source=fields["source"],
                raw_text=fields["raw_text"],
                keys=[ckey, fields["item_hash"]],
            )
            status = _hash_status(conn, hashes)
            if status == "suppressed":
                stats["suppressed_skipped"] += 1
                continue
            if status == "processed":
                stats["duplicates_skipped"] += 1
                continue

            existing = conn.execute(
                "SELECT 1 FROM ingest_queue WHERE canonical_key = ? OR item_hash = ? LIMIT 1",
                (ckey, fields["item_hash"]),
            ).fetchone()
            if existing is not None:
                stats["duplicates_skipped"] += 1
                continue

            payload_json = json.dumps(item, ensure_ascii=False)
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO ingest_queue (
                    canonical_key, item_hash, link, url, canonical_url, title, source,
                    payload_json, status, attempts, leased_by, leased_at,
                    lease_owner, lease_expires_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, NULL, NULL, NULL, '', ?, ?)
                """,
                (
                    ckey,
                    fields["item_hash"],
                    fields["url"],
                    fields["url"],
                    fields["canonical_url"],
                    fields["title"],
                    fields["source"],
                    payload_json,
                    now_iso,
                    now_iso,
                ),
            )
            if cur.rowcount and cur.rowcount > 0:
                stats["enqueued"] += 1
            else:
                stats["duplicates_skipped"] += 1
        conn.commit()
    finally:
        conn.close()
    return stats


def claim_batch(
    worker_id: str,
    limit: int = 10,
    lease_seconds: float | int = 300,
    max_attempts: int = 5,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """Atomically dead-letter exhausted expired leases and claim pending or expired-lease items."""
    if limit <= 0:
        return []

    now = dt.datetime.now(dt.timezone.utc)
    now_iso = _format_utc(now)
    ttl = max(0.0, float(lease_seconds))
    expires_iso = _format_utc(now + dt.timedelta(seconds=ttl))
    legacy_cutoff_iso = _format_utc(now - dt.timedelta(seconds=ttl))
    max_att = max(1, int(max_attempts))

    conn = _connect(db_path)
    claimed: list[dict[str, Any]] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        _normalize_legacy_lease_timestamps(conn)
        conn.execute(
            """
            UPDATE ingest_queue
            SET status = 'dead',
                lease_owner = NULL,
                leased_by = NULL,
                leased_at = NULL,
                lease_expires_at = NULL,
                last_error = COALESCE(NULLIF(last_error, ''), 'max_attempts_exceeded'),
                updated_at = ?
            WHERE status = 'leased'
              AND attempts >= ?
              AND (
                  (lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                  OR (lease_expires_at IS NULL AND (leased_at IS NULL OR leased_at <= ?))
              )
            """,
            (now_iso, max_att, now_iso, legacy_cutoff_iso),
        )
        rows = conn.execute(
            """
            SELECT id, canonical_key, item_hash, source, url, canonical_url, payload_json, attempts
            FROM ingest_queue
            WHERE (status = 'pending' AND attempts < ?)
               OR (
                   status = 'leased'
                   AND attempts < ?
                   AND (
                       (lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                       OR (lease_expires_at IS NULL AND (leased_at IS NULL OR leased_at <= ?))
                   )
               )
            ORDER BY id ASC
            LIMIT ?
            """,
            (max_att, max_att, now_iso, legacy_cutoff_iso, int(limit)),
        ).fetchall()

        for row in rows:
            new_attempts = int(row["attempts"] or 0) + 1
            conn.execute(
                """
                UPDATE ingest_queue
                SET status = 'leased',
                    leased_by = ?,
                    leased_at = ?,
                    lease_owner = ?,
                    lease_expires_at = ?,
                    attempts = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    str(worker_id),
                    now_iso,
                    str(worker_id),
                    expires_iso,
                    new_attempts,
                    now_iso,
                    row["id"],
                ),
            )
            try:
                payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
                if not isinstance(payload, dict):
                    payload = {"payload": payload}
            except ValueError:
                payload = {}

            entry = dict(payload)
            entry["id"] = row["id"]
            entry["canonical_key"] = row["canonical_key"]
            entry["item_hash"] = row["item_hash"]
            entry["attempts"] = new_attempts
            entry["lease_owner"] = str(worker_id)
            entry["lease_expires_at"] = expires_iso
            if row["source"] and "source" not in entry:
                entry["source"] = row["source"]
            if row["url"] and "url" not in entry:
                entry["url"] = row["url"]
            if row["canonical_url"] and "canonical_url" not in entry:
                entry["canonical_url"] = row["canonical_url"]
            claimed.append(entry)
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return claimed


def heartbeat_lease(
    item_hashes: list[str],
    worker_id: str,
    lease_seconds: float | int = 300,
    db_path: str | None = None,
) -> int:
    """Extend active lease expiration for items currently owned by worker_id."""
    keys = [str(k).strip() for k in (item_hashes or []) if str(k or "").strip()]
    if not keys:
        return 0

    now = dt.datetime.now(dt.timezone.utc)
    now_iso = _format_utc(now)
    expires_iso = _format_utc(now + dt.timedelta(seconds=max(0.0, float(lease_seconds))))

    conn = _connect(db_path)
    updated = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        chunk_size = 400
        for i in range(0, len(keys), chunk_size):
            chunk = keys[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            cur = conn.execute(
                f"""
                UPDATE ingest_queue
                SET lease_expires_at = ?, leased_at = ?, updated_at = ?
                WHERE status = 'leased'
                  AND (lease_owner = ? OR leased_by = ?)
                  AND (item_hash IN ({placeholders}) OR canonical_key IN ({placeholders}))
                """,
                [expires_iso, now_iso, now_iso, str(worker_id), str(worker_id), *chunk, *chunk],
            )
            if cur.rowcount and cur.rowcount > 0:
                updated += cur.rowcount
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return updated


def ack_items(
    item_hashes: list[str],
    status: str = "done",
    reason: str = "",
    worker_id: str | None = None,
    db_path: str | None = None,
    record_processed: bool = True,
) -> int:
    """Acknowledge queue items, clear leases, and optionally record processed_hashes."""
    keys = [str(k).strip() for k in (item_hashes or []) if str(k or "").strip()]
    if not keys:
        return 0

    now_iso = _format_utc()
    fenced_worker = str(worker_id) if worker_id is not None else None
    conn = _connect(db_path)
    acked = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        chunk_size = 400
        matched_rows: list[sqlite3.Row] = []
        for i in range(0, len(keys), chunk_size):
            chunk = keys[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            if fenced_worker is not None:
                if record_processed:
                    matched_rows.extend(
                        conn.execute(
                            f"""
                            SELECT canonical_key, item_hash, url, link, title, source
                            FROM ingest_queue
                            WHERE (item_hash IN ({placeholders}) OR canonical_key IN ({placeholders}))
                              AND (status = 'leased' AND (lease_owner = ? OR leased_by = ?))
                            """,
                            [*chunk, *chunk, fenced_worker, fenced_worker],
                        ).fetchall()
                    )
                cur = conn.execute(
                    f"""
                    UPDATE ingest_queue
                    SET status = ?,
                        leased_by = NULL,
                        leased_at = NULL,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        updated_at = ?
                    WHERE (item_hash IN ({placeholders}) OR canonical_key IN ({placeholders}))
                      AND (status = 'leased' AND (lease_owner = ? OR leased_by = ?))
                    """,
                    [status, now_iso, *chunk, *chunk, fenced_worker, fenced_worker],
                )
            else:
                if record_processed:
                    matched_rows.extend(
                        conn.execute(
                            f"""
                            SELECT canonical_key, item_hash, url, link, title, source
                            FROM ingest_queue
                            WHERE item_hash IN ({placeholders}) OR canonical_key IN ({placeholders})
                            """,
                            [*chunk, *chunk],
                        ).fetchall()
                    )
                cur = conn.execute(
                    f"""
                    UPDATE ingest_queue
                    SET status = ?,
                        leased_by = NULL,
                        leased_at = NULL,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        updated_at = ?
                    WHERE item_hash IN ({placeholders}) OR canonical_key IN ({placeholders})
                    """,
                    [status, now_iso, *chunk, *chunk],
                )
            if cur.rowcount and cur.rowcount > 0:
                acked += cur.rowcount

        if record_processed:
            hashes_to_record: set[str] = set()
            for row in matched_rows:
                hashes_to_record.update(
                    identity.candidate_hashes(
                        url=str(row["url"] or row["link"] or ""),
                        program_name=str(row["title"] or ""),
                        source=str(row["source"] or ""),
                        keys=[str(row["canonical_key"] or ""), str(row["item_hash"] or "")],
                    )
                )
            if fenced_worker is None:
                for k in keys:
                    hashes_to_record.add(
                        k
                        if len(k) == 32 and all(c in "0123456789abcdef" for c in k.lower())
                        else identity.get_hash(k)
                    )
            if hashes_to_record:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO processed_hashes (hash, status, reason, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [(h, status, reason, now_iso, now_iso) for h in sorted(hashes_to_record) if h],
                )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return acked


def fail_item(
    item_hash: str,
    error: str = "",
    requeue: bool = True,
    max_attempts: int = 5,
    worker_id: str | None = None,
    db_path: str | None = None,
) -> str:
    """Mark an item dead if requeue=False or attempts >= max_attempts, otherwise requeue as pending."""
    key = str(item_hash or "").strip()
    if not key:
        return "missing"

    now_iso = _format_utc()
    fenced_worker = str(worker_id) if worker_id is not None else None
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT id, status, attempts, lease_owner, leased_by
            FROM ingest_queue
            WHERE item_hash = ? OR canonical_key = ?
            """,
            (key, key),
        ).fetchone()
        if row is None:
            conn.commit()
            return "missing"

        current_status = str(row["status"] or "").strip().lower()
        if current_status in ("done", "acked"):
            conn.commit()
            return "stale_lease" if fenced_worker is not None else current_status

        if fenced_worker is not None:
            owner_matches = (
                str(row["lease_owner"] or "") == fenced_worker
                or str(row["leased_by"] or "") == fenced_worker
            )
            if current_status != "leased" or not owner_matches:
                conn.commit()
                return "stale_lease"

        attempts = int(row["attempts"] or 0)
        if not requeue or attempts >= int(max_attempts):
            conn.execute(
                """
                UPDATE ingest_queue
                SET status = 'dead',
                    leased_by = NULL,
                    leased_at = NULL,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (str(error or ""), now_iso, row["id"]),
            )
            result = "dead"
        else:
            conn.execute(
                """
                UPDATE ingest_queue
                SET status = 'pending',
                    leased_by = NULL,
                    leased_at = NULL,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (str(error or ""), now_iso, row["id"]),
            )
            result = "requeued"
        conn.commit()
        return result
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def queue_stats(db_path: str | None = None) -> dict[str, int]:
    """Return {status: count} breakdown across ingest_queue."""
    conn = _connect(db_path)
    try:
        cur = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM ingest_queue GROUP BY status"
        )
        return {str(row["status"]): int(row["cnt"]) for row in cur.fetchall()}
    finally:
        conn.close()


def list_pending(limit: int = 200, db_path: str | None = None) -> list[dict[str, Any]]:
    """Return pending ingest_queue items ordered by insertion id."""
    if limit <= 0:
        return []
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, canonical_key, item_hash, source, url, canonical_url,
                   title, payload_json, attempts, created_at
            FROM ingest_queue
            WHERE status = 'pending'
            ORDER BY id ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
                if not isinstance(payload, dict):
                    payload = {"payload": payload}
            except ValueError:
                payload = {}
            item = dict(payload)
            item.setdefault("canonical_key", row["canonical_key"])
            item.setdefault("item_hash", row["item_hash"])
            item.setdefault("source", row["source"])
            item.setdefault("url", row["url"])
            item.setdefault("canonical_url", row["canonical_url"])
            item.setdefault("title", row["title"])
            item["attempts"] = int(row["attempts"] or 0)
            item["created_at"] = row["created_at"]
            results.append(item)
        return results
    finally:
        conn.close()


def migrate_json_backlog(
    json_path: str | None = None,
    db_path: str | None = None,
) -> dict[str, int]:
    """Idempotently import items from a legacy scraped_backlog.json list into ingest_queue."""
    target_json = json_path or config.BACKLOG_FILE
    if not target_json or not os.path.exists(target_json):
        return {"loaded": 0, "enqueued": 0, "duplicates_skipped": 0, "suppressed_skipped": 0}

    with open(target_json, "r", encoding="utf-8") as fh:
        raw = fh.read().strip()
    if not raw:
        return {"loaded": 0, "enqueued": 0, "duplicates_skipped": 0, "suppressed_skipped": 0}

    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError(f"Backlog JSON must be a list: {target_json}")

    dict_items = [item for item in data if isinstance(item, dict)]
    counts = enqueue_items(dict_items, db_path=db_path)
    return {"loaded": len(dict_items), **counts}
