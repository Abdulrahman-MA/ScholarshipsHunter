from __future__ import annotations

from collections.abc import Iterable
import contextlib
import ctypes
import datetime as dt
import hashlib
import json
import os
import sqlite3
import threading
import time
from typing import Any

from . import config
from . import http_client


def _raw_md5(text: str) -> str:
    return hashlib.md5((text or "").strip().encode("utf-8")).hexdigest()


def get_hash(text: str) -> str:
    s = (text or "").strip()
    if s.lower().startswith(("http://", "https://")):
        s = http_client.canonicalize_url(s)
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _candidate_hashes(keys: Iterable[str]) -> list[str]:
    hashes: list[str] = []
    seen: set[str] = set()
    for raw_key in keys:
        if raw_key is None:
            continue
        k = str(raw_key).strip()
        if not k:
            continue
        for h in (get_hash(k), _raw_md5(k)):
            if h not in seen:
                seen.add(h)
                hashes.append(h)
    return hashes


_INITIALIZED_DBS: set[str] = set()
_INIT_LOCK = threading.Lock()


def init_db(db_path: str | None = None) -> None:
    path = db_path or config.PROCESSED_SQLITE_DB
    abs_path = os.path.normcase(os.path.abspath(path))
    with _INIT_LOCK:
        if abs_path in _INITIALIZED_DBS and os.path.exists(abs_path):
            return
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(abs_path, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("CREATE TABLE IF NOT EXISTS processed_hashes (hash TEXT PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS suppressed_hashes "
            "(hash TEXT PRIMARY KEY, reason TEXT, created_at TEXT)"
        )
        conn.commit()
    finally:
        conn.close()
    with _INIT_LOCK:
        _INITIALIZED_DBS.add(abs_path)


def is_processed_or_suppressed(keys: Iterable[str], db_path: str | None = None) -> bool:
    hashes = _candidate_hashes(keys)
    if not hashes:
        return False
    path = db_path or config.PROCESSED_SQLITE_DB
    init_db(path)
    conn = sqlite3.connect(path, timeout=30.0)
    try:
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
    path = db_path or config.PROCESSED_SQLITE_DB
    init_db(path)
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
            [(h,) for h in hashes],
        )
        conn.commit()
    finally:
        conn.close()


def mark_suppressed(
    keys: Iterable[str],
    reason: str = "cleaned",
    db_path: str | None = None,
) -> None:
    hashes = _candidate_hashes(keys)
    if not hashes:
        return
    path = db_path or config.PROCESSED_SQLITE_DB
    init_db(path)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO suppressed_hashes (hash, reason, created_at) VALUES (?, ?, ?)",
            [(h, reason, now_iso) for h in hashes],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
            [(h,) for h in hashes],
        )
        conn.commit()
    finally:
        conn.close()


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


def load_backlog(backlog_path: str | None = None) -> list[dict[str, Any]]:
    path = backlog_path or config.BACKLOG_FILE
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        return _read_backlog_unlocked(path)


def save_backlog(items: list[dict[str, Any]], backlog_path: str | None = None) -> None:
    path = backlog_path or config.BACKLOG_FILE
    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        _atomic_write_json(path, list(items))


def append_to_backlog(items: list[dict[str, Any]], backlog_path: str | None = None) -> int:
    path = backlog_path or config.BACKLOG_FILE
    if not items:
        return 0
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
            existing.append(dict(item))
            if l_canon:
                seen_links.add(l_canon)
            if t_hash:
                seen_text_hashes.add(t_hash)
            added += 1

        if added > 0 or not os.path.exists(path):
            _atomic_write_json(path, existing)
        return added


def remove_from_backlog(keys_or_texts: Iterable[str], backlog_path: str | None = None) -> int:
    path = backlog_path or config.BACKLOG_FILE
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

    with acquire_file_lock(_backlog_lock_path(path), timeout=30.0):
        existing = _read_backlog_unlocked(path)
        if not existing:
            return 0
        kept: list[dict[str, Any]] = []
        removed = 0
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
        return removed
