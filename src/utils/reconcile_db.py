import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import pandas as pd

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import config
from core import http_client
from core import queue_store


def _raw_md5(text: str) -> str:
    return hashlib.md5(text.strip().encode("utf-8")).hexdigest()


def _add_key_hashes(valid_hashes: set[str], key: str) -> None:
    cleaned = str(key or "").strip()
    if not cleaned:
        return
    valid_hashes.add(_raw_md5(cleaned))
    valid_hashes.add(queue_store.get_hash(cleaned))


def _cell_str(val) -> str:
    if val is None:
        return ""
    try:
        if pd.isna(val):
            return ""
    except (TypeError, ValueError):
        pass
    return str(val).strip()


def _collect_row_hashes(
    valid_hashes: set[str],
    link: str,
    title: str,
    source: str,
    inst: str,
) -> None:
    if link and link.lower() not in ("unspecified", "nan", "none", "n/a"):
        _add_key_hashes(valid_hashes, link)
        if link.lower().startswith(("http://", "https://")):
            _add_key_hashes(valid_hashes, http_client.canonicalize_url(link))

    if "catch that" in source.lower() and title:
        _add_key_hashes(valid_hashes, f"catch_{title}")

    if "gradschoolshopper" in source.lower() and title:
        parts = title.split(" at ", 1)
        if len(parts) == 2:
            specialty, school = parts[0].strip(), parts[1].strip()
            _add_key_hashes(valid_hashes, f"gss::{school}::{specialty}")
            _add_key_hashes(valid_hashes, f"{school}__Physics_{specialty}")
            _add_key_hashes(valid_hashes, f"{school}_Department of Physics_{specialty}")
        if inst:
            _add_key_hashes(valid_hashes, f"gss::{inst}::{parts[0].strip()}")
        if link:
            _add_key_hashes(valid_hashes, f"gss_{title}_{link}")
        _add_key_hashes(valid_hashes, title)

    if ("hussain" in source.lower() or "italy" in source.lower()) and link:
        if inst:
            _add_key_hashes(valid_hashes, f"Italy_Uni_{inst}_{link}")
            if inst.lower().endswith(", italy"):
                _add_key_hashes(valid_hashes, f"Italy_Uni_{inst[:-7].strip()}_{link}")
        if " - " in title:
            uni = title.split(" - ", 1)[0].strip()
            _add_key_hashes(valid_hashes, f"Italy_Uni_{uni}_{link}")


def _collect_dataframe_hashes(valid_hashes: set[str], df: pd.DataFrame) -> None:
    if df.empty:
        return
    for _, row in df.iterrows():
        _collect_row_hashes(
            valid_hashes,
            link=_cell_str(row.get("Link", "")),
            title=_cell_str(row.get("Title", "")),
            source=_cell_str(row.get("Web Source", "")),
            inst=_cell_str(row.get("Institution/Country", "")),
        )


def _backlog_eval_lock_context(backlog_path: str | None, target_backlog: str):
    abs_data_dir = os.path.normcase(os.path.abspath(config.DATA_DIR))
    abs_backlog = os.path.normcase(os.path.abspath(target_backlog))
    if (
        backlog_path is None
        or abs_backlog == abs_data_dir
        or abs_backlog.startswith(abs_data_dir + os.sep)
    ):
        return queue_store.acquire_file_lock(
            os.path.join(config.DATA_DIR, "backlog_evaluation.lock"),
            timeout=30.0,
        )
    return contextlib.nullcontext()


def reconcile(
    excel_path: str | None = None,
    db_path: str | None = None,
    backlog_path: str | None = None,
) -> dict:
    print("=" * 60)
    print(" DATABASE RECONCILIATION & ORPHAN HASH CLEANER ")
    print("=" * 60)

    target_excel = excel_path or config.OUTPUT_EXCEL_FILE
    target_db = db_path or config.PROCESSED_SQLITE_DB
    target_backlog = backlog_path or getattr(
        config, "BACKLOG_FILE", os.path.join(config.DATA_DIR, "scraped_backlog.json")
    )

    queue_store.init_db(target_db)

    abs_excel = os.path.abspath(target_excel)
    pending_csv = os.path.join(os.path.dirname(abs_excel), "data", "pending_exports.csv")

    with _backlog_eval_lock_context(backlog_path, target_backlog):
        with queue_store.acquire_file_lock(abs_excel + ".lock", timeout=30.0):
            if not os.path.exists(target_excel):
                print(f"[!] Error: {target_excel} not found.")
                return {"kept": 0, "removed": 0, "suppressed": 0, "pruned_backlog": 0}

            print(f"Loading {target_excel}...")
            frames: list[pd.DataFrame] = []
            with pd.ExcelFile(target_excel) as xf:
                if xf.sheet_names:
                    frames.append(pd.read_excel(xf, sheet_name=xf.sheet_names[0], keep_default_na=False))
                if "Archive_Done_Applied" in xf.sheet_names:
                    frames.append(pd.read_excel(xf, sheet_name="Archive_Done_Applied", keep_default_na=False))

            combined_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            print(f"Total rows across active + archive sheets: {len(combined_df)}")

            valid_hashes: set[str] = set()
            _collect_dataframe_hashes(valid_hashes, combined_df)

            if os.path.exists(pending_csv):
                try:
                    pending_df = pd.read_csv(pending_csv, keep_default_na=False)
                    _collect_dataframe_hashes(valid_hashes, pending_df)
                    print(f"Included {len(pending_df)} pending_exports.csv rows in valid hashes.")
                except Exception as e:
                    print(f"Note on pending_exports.csv: {e}")

        print(f"Computed {len(valid_hashes)} authoritative hashes from Excel/pending records.")

        gss_csv = os.path.join(config.DATA_DIR, "aip_physics_master.csv")
        if os.path.exists(gss_csv):
            try:
                gss_df = pd.read_csv(gss_csv)
                for _, r in gss_df.iterrows():
                    school = _cell_str(r.get("School", ""))
                    dept = _cell_str(r.get("Department", ""))
                    spec = _cell_str(r.get("Specialty", ""))
                    _add_key_hashes(valid_hashes, f"{school}_{dept}_{spec}")
                print("Preserved GradSchoolShopper master database hashes.")
            except Exception as e:
                print(f"Note on GSS CSV: {e}")

        cts_cache = os.path.join(config.DATA_DIR, "catchthatscholarship_cache.json")
        if os.path.exists(cts_cache):
            try:
                with open(cts_cache, "r", encoding="utf-8") as f:
                    cts_items = json.load(f)
                for it in cts_items:
                    t = str(it.get("title", "")).strip()
                    if t:
                        _add_key_hashes(valid_hashes, f"catch_{t}")
                print("Preserved Catch That Scholarship database hashes.")
            except Exception:
                pass

        conn = sqlite3.connect(target_db, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=30000;")
            cursor = conn.cursor()

            has_opps_table = (
                cursor.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='opportunities'"
                ).fetchone()
                is not None
            )
            if has_opps_table:
                opp_rows = cursor.execute(
                    "SELECT canonical_key, link, title, web_source, institution FROM opportunities"
                ).fetchall()
                for ckey, link, title, source, inst in opp_rows:
                    ckey_s = str(ckey or "").strip()
                    if ckey_s:
                        _add_key_hashes(valid_hashes, ckey_s)
                        if ckey_s.lower().startswith(("http://", "https://")):
                            _add_key_hashes(valid_hashes, http_client.canonicalize_url(ckey_s))
                    _collect_row_hashes(
                        valid_hashes,
                        link=str(link or "").strip(),
                        title=str(title or "").strip(),
                        source=str(source or "").strip(),
                        inst=str(inst or "").strip(),
                    )
                print(f"Included {len(opp_rows)} canonical opportunities rows in valid hashes.")

            cursor.execute("SELECT COUNT(*) FROM processed_hashes")
            old_count = cursor.fetchone()[0]
            print(f"Current SQLite processed hash count: {old_count}")

            conn.commit()
            if os.path.exists(target_db):
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                backup_db = target_db + ".bak"
                shutil.copy2(target_db, backup_db)
                print(f"Created safety backup of SQLite database at: {backup_db}")

            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute("SELECT hash FROM suppressed_hashes")
                suppressed_rows = [row[0] for row in cursor.fetchall() if row and row[0]]
                for sh in suppressed_rows:
                    valid_hashes.add(sh)
                print(f"Preserved {len(suppressed_rows)} suppressed hashes intact.")

                cursor.execute("SELECT hash FROM processed_hashes")
                existing_hashes = {row[0] for row in cursor.fetchall() if row and row[0]}

                to_insert = valid_hashes - existing_hashes
                to_delete = existing_hashes - valid_hashes

                if to_insert:
                    cursor.executemany(
                        "INSERT OR IGNORE INTO processed_hashes (hash) VALUES (?)",
                        [(h,) for h in to_insert],
                    )
                if to_delete:
                    delete_list = list(to_delete)
                    chunk_size = 400
                    for i in range(0, len(delete_list), chunk_size):
                        chunk = delete_list[i : i + chunk_size]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor.execute(
                            f"DELETE FROM processed_hashes WHERE hash IN ({placeholders})",
                            chunk,
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            cursor.execute("SELECT COUNT(*) FROM processed_hashes")
            new_count = cursor.fetchone()[0]
        finally:
            conn.close()

        pruned_backlog = 0
        if target_backlog and os.path.exists(target_backlog):
            backlog_items = queue_store.load_backlog(target_backlog)
            keys_to_prune: list[str] = []
            for item in backlog_items:
                if not isinstance(item, dict):
                    continue
                candidate_keys = [
                    str(item.get("link", "")).strip(),
                    str(item.get("text", "")).strip(),
                    *[str(x).strip() for x in (item.get("extra_hashes") or [])],
                ]
                candidate_keys = [k for k in candidate_keys if k]
                if candidate_keys and queue_store.is_processed_or_suppressed(
                    candidate_keys, db_path=target_db
                ):
                    keys_to_prune.extend(candidate_keys)
            if keys_to_prune:
                pruned_backlog = queue_store.remove_from_backlog(
                    keys_to_prune, backlog_path=target_backlog
                )

    removed = len(to_delete)
    print("=" * 60)
    print("Reconciliation Complete!")
    print(f"Authoritative Hashes Kept: {new_count}")
    print(f"Suppressed Hashes Preserved: {len(suppressed_rows)}")
    print(f"Premature/Orphaned Hashes Removed: {removed}")
    print(f"Backlog Items Pruned: {pruned_backlog}")
    print("=" * 60)

    return {
        "kept": new_count,
        "removed": removed,
        "suppressed": len(suppressed_rows),
        "pruned_backlog": pruned_backlog,
    }


if __name__ == "__main__":
    reconcile()
