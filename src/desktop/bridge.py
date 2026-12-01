from __future__ import annotations

import datetime as dt
import functools
import os
import webbrowser
from typing import Any
from urllib.parse import urlparse

from . import keys as keys_mod
from . import runner, tracker

IS_WIN = os.name == "nt"
MASK = "·" * 4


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
