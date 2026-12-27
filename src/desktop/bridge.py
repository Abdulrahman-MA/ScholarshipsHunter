from __future__ import annotations

import datetime as dt
import functools
import json
import os
import re
import webbrowser
from typing import Any
from urllib.parse import urlparse

from . import keys as keys_mod
from . import runner, tracker

IS_WIN = os.name == "nt"
MASK = "·" * 4
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_SAFE_ICS_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.ics$")
_MAX_DOC_CHARS = 48_000


def _key_pairs() -> list[tuple[str, str]]:
    from src.core import config

    return ([("groq", k) for k in config.GROQ_API_KEYS]
            + [("gemini", k) for k in config.GEMINI_API_KEYS])


def _daily_view(sched: dict) -> dict:
    return {"enabled": bool(sched.get("enabled")), "time": sched.get("time"),
            "next_run": sched.get("next_run"), "scheduled": sched.get("task_name") is not None}


def mask_key(key: Any) -> str:
    k = str(key or "").strip()
    if len(k) <= 8:
        return MASK
    return f"{k[:4]}{MASK}{k[-4:]}"


def _safe(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return {"error": str(exc) or type(exc).__name__}
    return wrapper


class Api:
    def __init__(self):
        self._tasks = runner.TaskManager()

    @_safe
    def get_overview(self):
        data = tracker.overview()
        data["next_sweep"] = runner.daily_schedule().get("next_run")
        return data

    @_safe
    def list_opportunities(self, filters=None):
        return tracker.query(tracker.load_rows(), filters or {})

    @_safe
    def get_sources(self):
        return self._tasks.sources()

    @_safe
    def run_task(self, key, args=None):
        self._tasks.start(key, args)
        return {"ok": True}

    @_safe
    def stop_task(self, key):
        self._tasks.stop(key)
        return {"ok": True}

    @_safe
    def get_logs(self, since=0):
        return self._tasks.logs(since)

    @_safe
    def get_status(self):
        return self._tasks.status()

    @_safe
    def get_settings(self):
        keys = [{"masked": mask_key(k), "provider": p} for p, k in _key_pairs()]
        return {"keys": keys, "daily": _daily_view(runner.daily_schedule())}

    @_safe
    def check_keys(self):
        pairs = _key_pairs()
        states = keys_mod.check_all(pairs)
        return {
            "keys": [{"masked": mask_key(k), "provider": p, "state": s}
                     for (p, k), s in zip(pairs, states)],
            "checked_at": dt.datetime.now().strftime("%H:%M:%S"),
        }

    @_safe
    def set_daily(self, enabled, time=None):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        return {"ok": True, "daily": _daily_view(runner.set_daily(enabled, time))}

    @_safe
    def mark_opportunity_status(self, row_id, status="Done", expected_key=None):
        from src.utils.clean_excel import mark_row_status

        if isinstance(row_id, bool):
            raise ValueError("row_id must be an integer >= 2")
        try:
            idx = int(row_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("row_id must be an integer >= 2") from exc
        if idx < 2:
            raise ValueError("row_id must be >= 2")
        if status not in ("Active", "Done", "Applied"):
            raise ValueError("status must be Active, Done, or Applied")
        default_path = tracker.REPO_ROOT / "scholarships_tracker.xlsx"
        kwargs = {"excel_path": str(tracker.TRACKER_PATH)} if tracker.TRACKER_PATH != default_path else {}
        res = mark_row_status(idx, status, archive_done=True, expected_key=expected_key, **kwargs)
        tracker.invalidate_cache()
        return {"ok": True, **(res if isinstance(res, dict) else {})}

    @_safe
    def clean_tracker_now(self, remove_stale=True, archive_done=True, remove_red=True):
        from src.utils.clean_excel import clean_tracker

        default_path = tracker.REPO_ROOT / "scholarships_tracker.xlsx"
        kwargs = {"excel_path": str(tracker.TRACKER_PATH)} if tracker.TRACKER_PATH != default_path else {}
        stats = clean_tracker(
            remove_stale=bool(remove_stale),
            archive_done=bool(archive_done),
            remove_red=bool(remove_red),
            **kwargs,
        )
        tracker.invalidate_cache()
        return {"ok": True, **(stats if isinstance(stats, dict) else {})}

    @_safe
    def open_link(self, url):
        url = str(url or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Only http(s) links can be opened")
        if not webbrowser.open(url):
            raise RuntimeError("Could not open the link")
        return {"ok": True}

    @_safe
    def open_tracker(self):
        path = tracker.TRACKER_PATH
        if not path.exists():
            raise FileNotFoundError("Tracker file does not exist yet")
        if IS_WIN:
            os.startfile(str(path))
        else:
            webbrowser.open(path.as_uri())
        return {"ok": True}

    @_safe
    def get_analytics(self):
        from src.analytics import build_marts, duck

        lake_dir = build_marts.resolve_lake_dir()
        opp_parquet = lake_dir / "opportunities.parquet"
        if not opp_parquet.exists():
            return {
                "ready": False,
                "lake_built_at": None,
                "funnel": [],
                "scores": [],
                "deadlines": [],
                "dups": [],
            }
        mtime = dt.datetime.fromtimestamp(opp_parquet.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        return {
            "ready": True,
            "lake_built_at": mtime,
            "funnel": duck.mart_source_funnel(lake_dir=lake_dir),
            "scores": duck.mart_score_distribution(lake_dir=lake_dir),
            "deadlines": duck.mart_deadline_calendar(lake_dir=lake_dir),
            "dups": duck.mart_dup_rate(lake_dir=lake_dir),
        }

    @_safe
    def rebuild_analytics_lake(self):
        from src.analytics import build_marts

        counts = build_marts.export_parquet_lake()
        return {"ok": True, "counts": counts}

    @_safe
    def semantic_search(self, query, top_k=12, item_types=None):
        from src.ai import embed
        from src.analytics import build_marts

        q = str(query or "").strip()
        if not q:
            raise ValueError("Enter a semantic search query")
        if isinstance(top_k, bool):
            raise ValueError("top_k must be an integer between 1 and 50")
        k = max(1, min(50, int(top_k or 12)))

        lake_dir = build_marts.resolve_lake_dir()
        parquet_path = lake_dir / embed.EMBEDDINGS_FILENAME
        manifest_path = lake_dir / embed.EMBEDDINGS_MANIFEST_FILENAME
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
        if not parquet_path.exists():
            return {"ready": False, "query": q, "results": [], "manifest": manifest}

        clean_types = None
        if isinstance(item_types, list):
            clean_types = [str(t).strip() for t in item_types if str(t).strip()]

        hits = embed.semantic_search(
            query=q,
            lake_dir=lake_dir,
            item_types=clean_types,
            top_k=k,
        )
        rows_by_key = {
            r.get("canonical_key"): r
            for r in tracker.load_rows()
            if r.get("canonical_key")
        }
        enriched = []
        for hit in hits:
            ckey = hit.get("canonical_key") or ""
            opp = rows_by_key.get(ckey)
            merged = dict(hit)
            if opp:
                merged.update({
                    "row_id": opp.get("id"),
                    "score": opp.get("score"),
                    "tier": opp.get("tier"),
                    "deadline": opp.get("deadline"),
                    "deadline_iso": opp.get("deadline_iso"),
                    "days_left": opp.get("days_left"),
                    "institution": opp.get("institution"),
                    "funding": opp.get("funding"),
                    "type": opp.get("type"),
                    "link": opp.get("link"),
                    "status": opp.get("status"),
                })
            enriched.append(merged)
        return {"ready": True, "query": q, "results": enriched, "manifest": manifest}

    @_safe
    def get_near_duplicates(self, threshold=0.88, max_pairs=50, cross_source_only=False):
        from src.ai import embed
        from src.analytics import build_marts

        if isinstance(threshold, bool) or isinstance(max_pairs, bool):
            raise ValueError("Invalid numeric parameter")
        thr = max(0.5, min(1.0, float(threshold if threshold is not None else 0.88)))
        lim = max(1, min(200, int(max_pairs if max_pairs is not None else 50)))

        lake_dir = build_marts.resolve_lake_dir()
        parquet_path = lake_dir / embed.EMBEDDINGS_FILENAME
        manifest_path = lake_dir / embed.EMBEDDINGS_MANIFEST_FILENAME
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
        if not parquet_path.exists():
            return {
                "ready": False,
                "pairs": [],
                "threshold": thr,
                "cross_source_only": bool(cross_source_only),
                "manifest": manifest,
            }

        pairs = embed.find_near_duplicates(
            lake_dir=lake_dir,
            threshold=thr,
            max_pairs=lim,
            cross_source_only=bool(cross_source_only),
        )
        return {
            "ready": True,
            "pairs": pairs,
            "threshold": thr,
            "cross_source_only": bool(cross_source_only),
            "manifest": manifest,
        }

    @_safe
    def rebuild_embeddings(self):
        from src.ai import embed

        manifest = embed.build_embedding_index()
        return {"ok": True, "manifest": manifest}

    @_safe
    def get_profiles(self):
        from src.assist import profiles as profiles_mod
        from src.assist import review as review_mod

        discovered = profiles_mod.list_profiles()
        profiles_out: list[dict[str, Any]] = []
        for entry in discovered:
            pid = entry.get("id")
            if not pid:
                continue
            try:
                full = profiles_mod.load_profile(pid).model_dump()
                full["source"] = entry.get("source") or "file"
                profiles_out.append(full)
            except Exception:
                profiles_out.append(dict(entry))

        rubrics_out: list[dict[str, Any]] = []
        for name in review_mod.list_rubrics():
            try:
                rub = review_mod.load_rubric(name)
                rubrics_out.append({
                    "key": name,
                    "id": rub.id,
                    "name": rub.name,
                    "version": rub.version,
                    "description": rub.description,
                    "criteria_count": len(rub.criteria),
                })
            except Exception:
                continue

        return {"profiles": profiles_out, "rubrics": rubrics_out}

    @_safe
    def get_checklist(self, canonical_key="", profile_id="physics_msc_template"):
        from src.assist import applier as applier_mod
        from src.assist import profiles as profiles_mod

        pid = str(profile_id or "physics_msc_template").strip()
        if not _SAFE_ID.match(pid):
            raise ValueError("Invalid profile identifier")
        profile = profiles_mod.load_profile(pid)

        key_str = str(canonical_key or "").strip()
        opp: dict[str, Any] | None = None
        try:
            opp = applier_mod.load_opportunity_from_store(key_str)
        except LookupError:
            opp = None

        if opp is None and key_str:
            for row in tracker.load_rows():
                if row.get("canonical_key") == key_str:
                    opp = row
                    break
        if opp is None:
            raise LookupError("No matching opportunity found for checklist evaluation")

        checklist = applier_mod.build_application_checklist(opp, profile)
        return checklist.model_dump()

    @_safe
    def review_document_text(self, document_text, canonical_key="", rubric="sop_review"):
        from src.assist import applier as applier_mod
        from src.assist import review as review_mod

        doc = str(document_text or "").strip()
        if not doc:
            raise ValueError("Paste your Statement of Purpose or paper draft before running a review")
        if len(doc) > _MAX_DOC_CHARS:
            raise ValueError(f"Document exceeds maximum length of {_MAX_DOC_CHARS:,} characters")

        rubric_key = str(rubric or "sop_review").strip()
        if not _SAFE_ID.match(rubric_key):
            raise ValueError("Invalid rubric identifier")

        opp_text = ""
        opp_title = ""
        key_str = str(canonical_key or "").strip()
        if key_str:
            opp: dict[str, Any] | None = None
            try:
                opp = applier_mod.load_opportunity_from_store(key_str)
            except LookupError:
                for row in tracker.load_rows():
                    if row.get("canonical_key") == key_str:
                        opp = row
                        break
            if opp is not None:
                opp_title = str(opp.get("title") or opp.get("Title") or "").strip()
                parts = []
                for field in (
                    "title", "institution", "opp_type", "type", "deadline",
                    "funding", "fields", "action_items", "ai_rationale", "rationale",
                    "notes", "raw_text",
                ):
                    val = opp.get(field)
                    if val is not None and str(val).strip():
                        parts.append(f"{field}: {str(val).strip()}")
                opp_text = "\n".join(parts)

        report = review_mod.review_document(
            document_text=doc,
            opportunity_text=opp_text,
            rubric=rubric_key,
        )
        payload = report.model_dump()
        payload["opportunity_title"] = opp_title
        payload["canonical_key"] = key_str
        return payload

    @_safe
    def export_deadlines_ics(self, limit=25, reminder_days=None, filename="deadlines.ics"):
        from src.assist import applier as applier_mod

        if isinstance(limit, bool):
            raise ValueError("limit must be an integer between 1 and 200")
        lim = max(1, min(200, int(limit or 25)))

        if reminder_days is None:
            days_tuple = (14, 7, 1)
        elif isinstance(reminder_days, str):
            parts = [p.strip() for p in reminder_days.split(",") if p.strip()]
            days_tuple = tuple(max(0, min(365, int(p))) for p in parts) or (14, 7, 1)
        elif isinstance(reminder_days, (list, tuple)):
            days_tuple = tuple(max(0, min(365, int(p))) for p in reminder_days if not isinstance(p, bool)) or (14, 7, 1)
        else:
            raise ValueError("reminder_days must be a comma-separated string or list of integers")

        fname = str(filename or "deadlines.ics").strip()
        if not _SAFE_ICS_NAME.match(fname):
            raise ValueError("filename must be a safe .ics file name such as 'deadlines.ics'")

        reports_root = (tracker.REPO_ROOT / "data" / "reports").resolve()
        out_path = (reports_root / fname).resolve()
        if not out_path.is_relative_to(reports_root):
            raise ValueError("Output path must stay inside data/reports/")

        rows = tracker.query(tracker.load_rows(), {"hide_stale": "1", "sort": "deadline"})["rows"]
        dated = [
            r for r in rows
            if r.get("deadline_iso")
            and (r.get("status") or "Active").lower() not in ("done", "applied", "completed", "submitted")
        ][:lim]

        res = applier_mod.export_ics_calendar(
            dated,
            output_path=out_path,
            reminder_days=days_tuple,
        )
        return {
            "ok": True,
            "events_written": res["events_written"],
            "skipped": res["skipped"],
            "output_path": out_path.relative_to(tracker.REPO_ROOT.resolve()).as_posix(),
            "ics_text": res["ics_text"],
        }
