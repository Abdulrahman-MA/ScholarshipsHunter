from __future__ import annotations

from collections.abc import Iterable, Mapping
import contextlib
import ctypes
import datetime as dt
import json
import os
import sqlite3
import sys
import threading
import time
from typing import Any

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.store import identity, migrate, queue as store_queue

from . import config
from . import http_client

DB_FILE: str | None = None
BACKLOG_FILE: str | None = None
PROCESSED_FILE: str | None = None
SUPPRESSED_FILE: str | None = None

_DEFAULT_REPO_DB = os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB))
_DEFAULT_REPO_BACKLOG = os.path.normcase(
    os.path.abspath(getattr(config, "BACKLOG_FILE", os.path.join(config.DATA_DIR, "scraped_backlog.json")))
)


def _resolve_db_path(db_path: str | None = None) -> str:
    return (
        db_path
        or globals().get("DB_FILE")
        or getattr(config, "DB_FILE", None)
        or config.PROCESSED_SQLITE_DB
    )


def _resolve_backlog_path(backlog_path: str | None = None) -> str:
    return (
        backlog_path
        or globals().get("BACKLOG_FILE")
        or getattr(config, "BACKLOG_FILE", None)
        or os.path.join(config.DATA_DIR, "scraped_backlog.json")
    )


def _should_sync_ingest_queue(
    backlog_path: str | None,
    db_path: str | None = None,
) -> bool:
    if db_path or globals().get("DB_FILE") or getattr(config, "DB_FILE", None):
        return True
    if os.path.normcase(os.path.abspath(config.PROCESSED_SQLITE_DB)) != _DEFAULT_REPO_DB:
        return True
    if backlog_path is not None:
        return False
    resolved = os.path.normcase(os.path.abspath(_resolve_backlog_path(None)))
    return resolved == _DEFAULT_REPO_BACKLOG


def _raw_md5(text: str) -> str:
    return identity.raw_md5(text)


def get_hash(text: str | Mapping[str, Any]) -> str:
    return identity.get_hash(text)


def _candidate_hashes(keys: Iterable[str]) -> list[str]:
    hashes: list[str] = []
    seen: set[str] = set()
    for raw_key in keys:
        if raw_key is None:
            continue
        k = str(raw_key).strip()
        if not k:
            continue
        for h in (identity.get_hash(k), identity.raw_md5(k)):
            if h not in seen:
                seen.add(h)
                hashes.append(h)
    return hashes


_INITIALIZED_DBS: set[str] = set()
_INIT_LOCK = threading.Lock()


def init_db(db_path: str | None = None) -> None:
    path = _resolve_db_path(db_path)
    abs_path = os.path.normcase(os.path.abspath(path))
    with _INIT_LOCK:
        if abs_path in _INITIALIZED_DBS and os.path.exists(abs_path):
            return
    migrate.apply_migrations(abs_path)
    with _INIT_LOCK:
        _INITIALIZED_DBS.add(abs_path)


def is_processed_or_suppressed(keys: Iterable[str], db_path: str | None = None) -> bool:
    hashes = _candidate_hashes(keys)
    if not hashes:
        return False
    path = _resolve_db_path(db_path)
    init_db(path)
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        chunk_size = 400
        for i in range(0, len(hashes), chunk_size):
            chunk = hashes[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            cur = conn.execute(
                f"SELECT 1 FROM processed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
                chunk,
            )
            if cur.fetchone() is not None:
                return True
            cur = conn.execute(
                f"SELECT 1 FROM suppressed_hashes WHERE hash IN ({placeholders}) LIMIT 1",
                chunk,
            )
            if cur.fetchone() is not None:
                return True
        return False
    finally:
        conn.close()


def mark_processed(keys: Iterable[str], db_path: str | None = None) -> None:
    hashes = _candidate_hashes(keys)
    if not hashes:
        return
    path = _resolve_db_path(db_path)
    init_db(path)
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
            [(h,) for h in hashes],
        )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def mark_suppressed(
    keys: Iterable[str],
    reason: str = "cleaned",
    db_path: str | None = None,
    canonical_key: str = "",
) -> None:
    hashes = _candidate_hashes(keys)
    if not hashes:
        return
    path = _resolve_db_path(db_path)
    init_db(path)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("BEGIN IMMEDIATE")
        supp_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(suppressed_hashes)").fetchall()
        }
        if "canonical_key" in supp_cols:
            conn.executemany(
                "INSERT OR REPLACE INTO suppressed_hashes (hash, canonical_key, reason, created_at) VALUES (?, ?, ?, ?)",
                [(h, str(canonical_key or ""), reason, now_iso) for h in hashes],
            )
        else:
            conn.executemany(
                "INSERT OR REPLACE INTO suppressed_hashes (hash, reason, created_at) VALUES (?, ?, ?)",
                [(h, reason, now_iso) for h in hashes],
            )
        conn.executemany(
            "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
            [(h,) for h in hashes],
        )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def enqueue_items(items: list[dict[str, Any]], db_path: str | None = None) -> dict[str, int]:
    return store_queue.enqueue_items(items, db_path=_resolve_db_path(db_path))


def claim_batch(
    worker_id: str,
    limit: int = 10,
    lease_seconds: float | int = 300,
    max_attempts: int = 5,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    return store_queue.claim_batch(
        worker_id=worker_id,
        limit=limit,
        lease_seconds=lease_seconds,
        max_attempts=max_attempts,
        db_path=_resolve_db_path(db_path),
    )


def heartbeat_lease(
    item_hashes: list[str],
    worker_id: str,
    lease_seconds: float | int = 300,
    db_path: str | None = None,
) -> int:
    return store_queue.heartbeat_lease(
        item_hashes=item_hashes,
        worker_id=worker_id,
        lease_seconds=lease_seconds,
        db_path=_resolve_db_path(db_path),
    )


def ack_items(
    item_hashes: list[str],
    status: str = "done",
    reason: str = "",
    worker_id: str | None = None,
    db_path: str | None = None,
    record_processed: bool = True,
) -> int:
    return store_queue.ack_items(
        item_hashes=item_hashes,
        status=status,
        reason=reason,
        worker_id=worker_id,
        db_path=_resolve_db_path(db_path),
        record_processed=record_processed,
    )


def fail_item(
    item_hash: str,
    error: str = "",
    requeue: bool = True,
    max_attempts: int = 5,
    worker_id: str | None = None,
    db_path: str | None = None,
) -> str:
    return store_queue.fail_item(
        item_hash=item_hash,
        error=error,
        requeue=requeue,
        max_attempts=max_attempts,
        worker_id=worker_id,
        db_path=_resolve_db_path(db_path),
    )


def queue_stats(db_path: str | None = None) -> dict[str, int]:
    return store_queue.queue_stats(db_path=_resolve_db_path(db_path))


def list_pending(limit: int = 200, db_path: str | None = None) -> list[dict[str, Any]]:
    return store_queue.list_pending(limit=limit, db_path=_resolve_db_path(db_path))


def migrate_json_backlog(
    json_path: str | None = None,
    db_path: str | None = None,
) -> dict[str, int]:
    return store_queue.migrate_json_backlog(
        json_path=_resolve_backlog_path(json_path),
        db_path=_resolve_db_path(db_path),
    )


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_info = 0x1000
        still_active = 259
        error_access_denied = 5
        handle = ctypes.windll.kernel32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return ctypes.windll.kernel32.GetLastError() == error_access_denied
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == still_active
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read_lock_info(lock_path: str) -> tuple[int, float]:
    try:
        with open(lock_path, "r", encoding="utf-8") as fh:
            raw = fh.read().strip()
        parts = raw.split(":")
        pid = int(parts[0]) if parts and parts[0].isdigit() else 0
        # Lock token format is "{pid}:{tid}:{timestamp}" (or legacy "{pid}:{timestamp}").
        ts = float(parts[-1]) if len(parts) > 1 else 0.0
        return pid, ts
    except OSError:
        return 0, 0.0
    except ValueError:
        return 0, 0.0


_LOCKS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[str, threading.Lock] = {}


def _get_thread_lock(abs_lock: str) -> threading.Lock:
    key = os.path.normcase(abs_lock)
    with _LOCKS_GUARD:
        lock = _IN_PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _IN_PROCESS_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def acquire_file_lock(lock_path: str, timeout: float = 30.0):
    abs_lock = os.path.abspath(lock_path)
    os.makedirs(os.path.dirname(abs_lock), exist_ok=True)
    deadline = time.monotonic() + max(0.1, float(timeout))
    thread_lock = _get_thread_lock(abs_lock)

    remaining_for_thread = max(0.01, deadline - time.monotonic())
    if not thread_lock.acquire(timeout=remaining_for_thread):
        raise TimeoutError(f"Timed out after {timeout}s waiting for thread lock: {abs_lock}")

    token = f"{os.getpid()}:{threading.get_ident()}:{time.time()}"
    acquired = False

    try:
        while True:
            try:
                fd = os.open(abs_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, token.encode("utf-8"))
                finally:
                    os.close(fd)
                acquired = True
                break
            except FileExistsError:
                pid, lock_ts = _read_lock_info(abs_lock)
                now_wall = time.time()
                if pid > 0 and not _is_pid_alive(pid):
                    try:
                        os.remove(abs_lock)
                        continue
                    except OSError:
                        pass
                elif pid == 0 and (lock_ts == 0.0 or (now_wall - lock_ts) > 2.0):
                    try:
                        if os.path.exists(abs_lock):
                            stat_age = now_wall - os.path.getmtime(abs_lock)
                            if stat_age > 2.0:
                                os.remove(abs_lock)
                                continue
                    except OSError:
                        pass

                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out after {timeout}s waiting for lock held by PID {pid}: {abs_lock}"
                    )
                time.sleep(0.05)

        yield
    finally:
        if acquired:
            for _ in range(10):
                try:
                    if os.path.exists(abs_lock):
                        with open(abs_lock, "r", encoding="utf-8") as fh:
                            current = fh.read().strip()
                        if current == token:
                            os.remove(abs_lock)
                    break
                except PermissionError:
                    time.sleep(0.02)
                except OSError:
                    break
        thread_lock.release()


def _backlog_lock_path(backlog_path: str) -> str:
    parent = os.path.dirname(os.path.abspath(backlog_path))
    return os.path.join(parent, "backlog_io.lock")


def _quarantine_corrupt_backlog(path: str) -> str:
    stamp = time.time_ns()
    corrupt_path = f"{path}.corrupt.{stamp}"
    counter = 1
    while os.path.exists(corrupt_path):
        corrupt_path = f"{path}.corrupt.{stamp}.{counter}"
        counter += 1
    try:
        os.replace(path, corrupt_path)
    except OSError:
        pass
    return corrupt_path


def _read_backlog_unlocked(path: str) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        corrupt_path = _quarantine_corrupt_backlog(path)
        raise ValueError(f"Corrupt backlog JSON quarantined to {corrupt_path}: {exc}") from exc
    if not isinstance(data, list):
        corrupt_path = _quarantine_corrupt_backlog(path)
        raise ValueError(f"Backlog JSON must be a list; quarantined to {corrupt_path}")
    return data


def _atomic_write_json(path: str, data: list[dict[str, Any]]) -> None:
    abs_path = os.path.abspath(path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    tmp_path = f"{abs_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp_path, abs_path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _backlog_item_identity(entry: dict[str, Any]) -> tuple[str, str, str]:
    raw_link = str(
        entry.get("link") or entry.get("url") or entry.get("canonical_url") or ""
    ).strip()
    canon_link = http_client.canonicalize_url(raw_link) if raw_link else ""
    raw_title = str(
        entry.get("title") or entry.get("Title") or entry.get("program_name") or ""
    ).strip()
    raw_inst = str(
        entry.get("institution") or entry.get("Institution/Country") or entry.get("Institution") or ""
    ).strip()
    raw_text = str(entry.get("text") or entry.get("raw_text") or "").strip()

    ckey = str(entry.get("canonical_key") or "").strip() or identity.canonical_key_for_row(
        raw_link, raw_title, raw_inst
    )
    if (not ckey or ckey == "nolink::::") and raw_text:
        ckey = f"text::{identity.raw_md5(raw_text)}"
    if ckey == "nolink::::":
        ckey = ""

    item_hash = str(entry.get("item_hash") or "").strip() or identity.get_hash(
        raw_link or ckey or raw_text or entry
    )
    return item_hash, ckey, canon_link


def load_backlog(
    backlog_path: str | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    path = _resolve_backlog_path(backlog_path)
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        items = _read_backlog_unlocked(path)
    if not _should_sync_ingest_queue(backlog_path, db_path):
        return items

    pending = list_pending(limit=100000, db_path=db_path)
    if not items:
        return pending
    if not pending:
        return items

    seen_hashes: set[str] = set()
    seen_ckeys: set[str] = set()
    seen_links: set[str] = set()
    merged: list[dict[str, Any]] = list(items)
    for entry in items:
        if not isinstance(entry, dict):
            continue
        ihash, ckey, canon_link = _backlog_item_identity(entry)
        if ihash:
            seen_hashes.add(ihash)
        if ckey:
            seen_ckeys.add(ckey)
        if canon_link:
            seen_links.add(canon_link)

    for p_item in pending:
        if not isinstance(p_item, dict):
            continue
        ihash, ckey, canon_link = _backlog_item_identity(p_item)
        if (
            (ihash and ihash in seen_hashes)
            or (ckey and ckey in seen_ckeys)
            or (canon_link and canon_link in seen_links)
        ):
            continue
        merged.append(p_item)
        if ihash:
            seen_hashes.add(ihash)
        if ckey:
            seen_ckeys.add(ckey)
        if canon_link:
            seen_links.add(canon_link)
    return merged


def save_backlog(
    items: list[dict[str, Any]],
    backlog_path: str | None = None,
    db_path: str | None = None,
) -> None:
    path = _resolve_backlog_path(backlog_path)
    items_list = list(items)
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        _atomic_write_json(path, items_list)
    if _should_sync_ingest_queue(backlog_path, db_path):
        dict_items = [it for it in items_list if isinstance(it, dict)]
        if dict_items:
            enqueue_items(dict_items, db_path=db_path)


def append_to_backlog(
    items: list[dict[str, Any]],
    backlog_path: str | None = None,
    db_path: str | None = None,
) -> int:
    path = _resolve_backlog_path(backlog_path)
    if not items:
        return 0
    added_items: list[dict[str, Any]] = []
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        existing = _read_backlog_unlocked(path)
        seen_links: set[str] = set()
        seen_text_hashes: set[str] = set()
        for entry in existing:
            if not isinstance(entry, dict):
                continue
            l_val = str(entry.get("link", "") or "").strip()
            if l_val:
                seen_links.add(http_client.canonicalize_url(l_val))
            t_val = str(entry.get("text", "") or "").strip()
            if t_val:
                seen_text_hashes.add(get_hash(t_val))

        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            l_raw = str(item.get("link", "") or "").strip()
            l_canon = http_client.canonicalize_url(l_raw) if l_raw else ""
            t_raw = str(item.get("text", "") or "").strip()
            t_hash = get_hash(t_raw) if t_raw else ""
            if not l_canon and not t_hash:
                continue
            if l_canon and l_canon in seen_links:
                continue
            if t_hash and t_hash in seen_text_hashes:
                continue
            copy_item = dict(item)
            existing.append(copy_item)
            added_items.append(copy_item)
            if l_canon:
                seen_links.add(l_canon)
            if t_hash:
                seen_text_hashes.add(t_hash)
            added += 1

        if added > 0 or not os.path.exists(path):
            _atomic_write_json(path, existing)

    if added_items and _should_sync_ingest_queue(backlog_path, db_path):
        enqueue_items(added_items, db_path=db_path)
    return added


add_to_backlog = append_to_backlog


def enqueue_backlog_items(
    items: list[dict[str, Any]],
    db_path: str | None = None,
    backlog_path: str | None = None,
) -> dict[str, int]:
    """Enqueue items into SQLite ingest_queue (and mirror to JSON if backlog_path is set)."""
    stats = enqueue_items(items, db_path=db_path)
    if backlog_path is not None or globals().get("BACKLOG_FILE") is not None:
        append_to_backlog(items, backlog_path=backlog_path, db_path=db_path)
    return stats


def remove_from_backlog(
    keys_or_texts: Iterable[str],
    backlog_path: str | None = None,
    db_path: str | None = None,
) -> int:
    path = _resolve_backlog_path(backlog_path)
    raw_targets: set[str] = set()
    canon_targets: set[str] = set()
    hash_targets: set[str] = set()

    for raw_k in keys_or_texts:
        if raw_k is None:
            continue
        k = str(raw_k).strip()
        if not k:
            continue
        raw_targets.add(k)
        canon_targets.add(http_client.canonicalize_url(k))
        hash_targets.add(get_hash(k))
        hash_targets.add(_raw_md5(k))

    if not raw_targets:
        return 0

    removed = 0
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        existing = _read_backlog_unlocked(path)
        if existing:
            kept: list[dict[str, Any]] = []
            for item in existing:
                if not isinstance(item, dict):
                    kept.append(item)
                    continue
                l_raw = str(item.get("link", "") or "").strip()
                l_canon = http_client.canonicalize_url(l_raw) if l_raw else ""
                t_raw = str(item.get("text", "") or "").strip()
                t_hash = get_hash(t_raw) if t_raw else ""
                t_raw_hash = _raw_md5(t_raw) if t_raw else ""
                l_hash = get_hash(l_raw) if l_raw else ""
                l_raw_hash = _raw_md5(l_raw) if l_raw else ""

                matched = (
                    (l_raw and l_raw in raw_targets)
                    or (l_canon and l_canon in canon_targets)
                    or (l_hash and l_hash in hash_targets)
                    or (l_raw_hash and l_raw_hash in hash_targets)
                    or (t_raw and t_raw in raw_targets)
                    or (t_hash and t_hash in hash_targets)
                    or (t_raw_hash and t_raw_hash in hash_targets)
                )
                if matched:
                    removed += 1
                else:
                    kept.append(item)

            if removed > 0:
                _atomic_write_json(path, kept)

    if _should_sync_ingest_queue(backlog_path, db_path):
        ack_targets = set(raw_targets | canon_targets | hash_targets)
        for k in raw_targets:
            ack_targets.add(f"text::{_raw_md5(k)}")
            if k.lower().startswith(("http://", "https://")):
                ack_targets.add(identity.canonical_key_for_row(k))
        acked = store_queue.ack_items(
            sorted(t for t in ack_targets if t),
            status="done",
            db_path=_resolve_db_path(db_path),
            record_processed=False,
        )
        if removed == 0:
            removed = acked
    return removed
