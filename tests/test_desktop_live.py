"""Tests for desktop key health probing, daily-schedule control, browser-preview server,
mark_opportunity_status, clean_tracker_now, Archive_Done_Applied preservation, and re-evaluation.

No network: probes use a fake opener, schtasks uses a fake runner, the server
is driven over loopback with a stub Api.
"""
import datetime as dt
import io
import json
import sqlite3
import sys
import threading
import types
import urllib.error
import urllib.request
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core import config, exporter, queue_store
from src.desktop import keys, runner, server, tracker
from src.desktop.bridge import Api

SECRET = "gsk_" + "Q" * 40 + "a91f"


@pytest.mark.parametrize("status, body, state", [
    (200, "", keys.HEALTHY),
    (429, "", keys.RATE_LIMITED),
    (401, "", keys.INVALID),
    (403, "", keys.INVALID),
    (400, '{"error":{"details":[{"reason":"API_KEY_INVALID"}]}}', keys.INVALID),
    (500, "", "HTTP 500"),
])
def test_classify(status, body, state):
    assert keys.classify(status, body) == state


def test_requests_carry_key_in_headers_never_url():
    g = keys.build_request("groq", SECRET)
    assert g.get_header("Authorization") == f"Bearer {SECRET}" and SECRET not in g.full_url
    m = keys.build_request("gemini", SECRET)
    assert m.get_header("X-goog-api-key") == SECRET and SECRET not in m.full_url
    with pytest.raises(ValueError):
        keys.build_request("openai", SECRET)


class _Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http_error(code, body=b""):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body))


def test_probe_maps_transport_outcomes():
    assert keys.probe("groq", SECRET, opener=lambda r, timeout: _Resp(200)) == keys.HEALTHY

    def raise_(exc):
        def opener(req, timeout):
            raise exc
        return opener

    assert keys.probe("groq", SECRET, opener=raise_(_http_error(429))) == keys.RATE_LIMITED
    assert keys.probe("gemini", SECRET, opener=raise_(
        _http_error(400, b"API key not valid. Please pass a valid API key."))) == keys.INVALID
    assert keys.probe("groq", SECRET, opener=raise_(urllib.error.URLError("dns"))) == keys.UNREACHABLE
    assert keys.probe("groq", SECRET, opener=raise_(TimeoutError())) == keys.UNREACHABLE


def test_check_all_keeps_order_and_handles_empty():
    pairs = [("groq", "a"), ("gemini", "b"), ("groq", "c")]
    assert keys.check_all(pairs, lambda p, k: f"{p}:{k}") == ["groq:a", "gemini:b", "groq:c"]
    assert keys.check_all([]) == []


def test_bridge_check_keys_masks_and_never_leaks(monkeypatch):
    import src.desktop.bridge as bridge
    monkeypatch.setattr(bridge, "_key_pairs", lambda: [("groq", SECRET), ("gemini", "AIza" + "z" * 35)])
    monkeypatch.setattr(bridge.keys_mod, "check_all", lambda pairs: [keys.HEALTHY, keys.INVALID])
    out = Api().check_keys()
    assert [k["state"] for k in out["keys"]] == [keys.HEALTHY, keys.INVALID]
    assert out["keys"][0]["masked"] == "gsk_····a91f"
    assert SECRET not in json.dumps(out) and "Q" * 10 not in json.dumps(out)


CSV = (
    '"HostName","TaskName","Next Run Time","Status","Task To Run","Start Time","Scheduled Task State"\n'
    '"PC","\\Other","N/A","Ready","C:\\x.exe","9:00:00 AM","Enabled"\n'
    '"PC","\\Hunter","11/5/2026 7:30:00 PM","Ready","\\"C:\\repo\\RunDaily.bat\\"","7:30:00 PM","Disabled"\n'
)


def test_parse_schedule_csv_picks_rundaily_entry():
    s = runner.parse_schedule_csv(CSV)
    assert s == {"enabled": False, "time": "19:30", "next_run": "11/5/2026 7:30:00 PM", "task_name": "\\Hunter"}
    assert runner.parse_schedule_csv(CSV.splitlines()[0] + "\n")["task_name"] is None


@pytest.mark.parametrize("raw, hhmm", [
    ("7:00:00 AM", "07:00"), ("12:05:00 AM", "00:05"), ("12:05:00 PM", "12:05"),
    ("19:45:00", "19:45"), ("07:00", "07:00"), ("N/A", None), (None, None), ("25:00", None),
])
def test_to_hhmm(raw, hhmm):
    assert runner.to_hhmm(raw) == hhmm


def test_schedule_command_branches():
    bat = Path("C:/repo/RunDaily.bat")
    none = {"task_name": None, "time": None}
    create = runner.schedule_command(none, True, "06:15", bat)
    assert create[:4] == ["schtasks", "/Create", "/SC", "DAILY"]
    assert create[create.index("/TR") + 1] == f'"{bat}"' and create[create.index("/ST") + 1] == "06:15"
    assert runner.schedule_command(none, True, None, bat)[-2:] == [runner.DEFAULT_DAILY_TIME, "/F"]
    assert runner.schedule_command(none, False, None, bat) is None

    cur = {"task_name": "\\Hunter", "time": "07:00"}
    assert runner.schedule_command(cur, False, None) == ["schtasks", "/Change", "/TN", "\\Hunter", "/DISABLE"]
    assert runner.schedule_command(cur, True, "07:00") == ["schtasks", "/Change", "/TN", "\\Hunter", "/ENABLE"]
    assert runner.schedule_command(cur, True, "08:00")[-2:] == ["/ST", "08:00"]


def test_set_daily_runs_schtasks_and_surfaces_failure(monkeypatch):
    monkeypatch.setattr(runner, "IS_WIN", True)
    monkeypatch.setattr(runner, "daily_schedule", lambda force=False: {"task_name": "\\Hunter", "time": "07:00",
                                                                     "enabled": True, "next_run": None})
    calls = []

    def ok(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    runner.set_daily(False, None, run=ok)
    assert calls == [["schtasks", "/Change", "/TN", "\\Hunter", "/DISABLE"]]

    def bad(cmd, **kw):
        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"ERROR: Access is denied.")

    with pytest.raises(RuntimeError, match="Access is denied"):
        runner.set_daily(True, "08:00", run=bad)
    with pytest.raises(ValueError):
        runner.set_daily(True, "8am", run=ok)


def test_bridge_set_daily_rejects_non_bool():
    assert "error" in Api().set_daily("yes", "07:00")


class _StubApi:
    def get_status(self):
        return {"running": []}

    def echo(self, *args):
        return {"args": list(args)}

    def _private(self):
        return {"leak": True}


@pytest.fixture
def live_server():
    srv, url = server.make_server(0, api=_StubApi(), token="T0KEN")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = url.split("/index.html")[0]
    yield srv, base, url
    srv.shutdown()
    srv.server_close()


def _post(base, path, body=b'{"args":[]}', token="T0KEN", host=None):
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    if token is not None:
        req.add_header("X-Hunter-Token", token)
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server_url_and_bind(live_server):
    srv, base, url = live_server
    assert srv.server_address[0] == "127.0.0.1"
    assert url.endswith("#token=T0KEN") and "T0KEN" not in url.split("#")[0]


def test_server_calls_real_methods_with_token(live_server):
    _, base, _ = live_server
    assert _post(base, "/api/get_status") == (200, {"running": []})
    assert _post(base, "/api/echo", b'{"args":[1,"a",true]}') == (200, {"args": [1, "a", True]})


@pytest.mark.parametrize("kwargs, status", [
    ({"token": None}, 401),
    ({"token": "wrong"}, 401),
    ({"host": "evil.example:80"}, 403),
])
def test_server_rejects_untrusted_callers(live_server, kwargs, status):
    _, base, _ = live_server
    assert _post(base, "/api/get_status", **kwargs)[0] == status


def test_server_blocks_private_and_unknown_and_bad_bodies(live_server):
    _, base, _ = live_server
    assert _post(base, "/api/_private")[0] == 404
    assert _post(base, "/api/nope")[0] == 404
    assert _post(base, "/api/echo", b"not json")[0] == 400
    assert _post(base, "/api/echo", b'{"args":"x"}')[0] == 400
    assert _post(base, "/api/get_status", b'{"args":[1,2,3]}')[1].get("error")


def test_server_serves_ui_without_mock(live_server):
    _, base, _ = live_server
    with urllib.request.urlopen(base + "/index.html", timeout=5) as r:
        html = r.read().decode("utf-8")
    assert "http-bridge.js" in html and "mock.js" not in html
    assert not (server.UI_DIR / "mock.js").exists()


def test_real_api_exposes_new_methods_and_no_whatsapp_tasks():
    names = set(server.public_methods(Api()))
    assert {
        "check_keys",
        "set_daily",
        "get_settings",
        "run_task",
        "mark_opportunity_status",
        "clean_tracker_now",
    } <= names
    assert not any(n.startswith("_") for n in names)
    assert "whatsapp" not in runner.TASKS
    assert {"portals", "genie", "seed_harvest"} <= set(runner.TASKS)


def _opp(score, rationale, link="https://x.example/msc", deadline="2027-03-01", title="MSc Physics"):
    return types.SimpleNamespace(
        category="Physics", opportunity_title=title, opportunity_type="Masters",
        deadline=deadline, funding_status="Fully funded", fields_of_study=["Physics"],
        application_link=link, action_items="Apply",
        institution_or_country="Univ", match_score=score, reasoning=rationale)


def _export(path, score, rationale, replace=None, link="https://x.example/msc",
            deadline="2027-03-01", title="MSc Physics"):
    item = {
        "opp": _opp(score, rationale, link=link, deadline=deadline, title=title),
        "msg": {"source": "PortalFeeds", "text": "t", "scraped_date": "Dec 1, 2026"},
    }
    exporter.export_to_excel([item], str(path), replace_links=replace)


def _patch_isolated_data(monkeypatch, tmp_path):
    db_path = tmp_path / "processed.db"
    backlog_path = tmp_path / "backlog.json"
    tracker_path = tmp_path / "tracker.xlsx"
    for mod_name in ("src.core.config", "core.config"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            monkeypatch.setattr(mod, "PROCESSED_SQLITE_DB", str(db_path))
            monkeypatch.setattr(mod, "BACKLOG_FILE", str(backlog_path))
            monkeypatch.setattr(mod, "OUTPUT_EXCEL_FILE", str(tracker_path))
    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    monkeypatch.setattr(config, "BACKLOG_FILE", str(backlog_path))
    monkeypatch.setattr(config, "OUTPUT_EXCEL_FILE", str(tracker_path))
    monkeypatch.setattr(tracker, "TRACKER_PATH", tracker_path)
    tracker.invalidate_cache()
    queue_store.init_db(str(db_path))
    return tracker_path, db_path


def test_bridge_mark_status_clean_tracker_and_archive_preservation(tmp_path, monkeypatch):
    tracker_path, db_path = _patch_isolated_data(monkeypatch, tmp_path)
    future_date = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    past_date = (dt.date.today() - dt.timedelta(days=10)).isoformat()

    _export(tracker_path, 88, "strong fit", link="https://x.example/active", deadline=future_date, title="Active MSc")
    _export(tracker_path, 84, "done fit", link="https://x.example/done", deadline=future_date, title="Done Fellowship")
    _export(tracker_path, 80, "expired fit", link="https://x.example/stale", deadline=past_date, title="Stale Program")

    api = Api()
    assert "error" in api.mark_opportunity_status(1, "Done")
    assert "error" in api.mark_opportunity_status(True, "Done")
    assert "error" in api.mark_opportunity_status(2, "InvalidStatus")

    res_applied = api.mark_opportunity_status(3, "Applied")
    assert res_applied["ok"] is True
    assert res_applied["status"] == "Applied"
    assert res_applied["archived"] is True

    listed = api.list_opportunities({})
    by_title = {r["title"]: r for r in listed["rows"]}
    assert "Done Fellowship" not in by_title
    assert by_title["Active MSc"]["deadline"] == future_date
    assert by_title["Active MSc"]["scraped_date"] == "2026-12-01"

    wb_immediate = openpyxl.load_workbook(tracker_path)
    assert "Archive_Done_Applied" in wb_immediate.sheetnames
    archive_immediate = pd.read_excel(tracker_path, sheet_name="Archive_Done_Applied", keep_default_na=False)
    assert list(archive_immediate["Title"]) == ["Done Fellowship"]

    cleaned = api.clean_tracker_now(remove_stale=True, archive_done=True, remove_red=True)
    assert cleaned["ok"] is True
    assert cleaned["archived_done"] == 0
    assert cleaned["removed_stale"] == 1
    assert cleaned["kept"] == 1

    wb = openpyxl.load_workbook(tracker_path)
    assert "Archive_Done_Applied" in wb.sheetnames
    archive_df = pd.read_excel(tracker_path, sheet_name="Archive_Done_Applied", keep_default_na=False)
    assert list(archive_df["Title"]) == ["Done Fellowship"]

    _export(tracker_path, 91, "brand new", link="https://x.example/new", deadline=future_date, title="New MSc")
    wb_after = openpyxl.load_workbook(tracker_path)
    assert "Archive_Done_Applied" in wb_after.sheetnames
    archive_after = pd.read_excel(tracker_path, sheet_name="Archive_Done_Applied", keep_default_na=False)
    assert list(archive_after["Title"]) == ["Done Fellowship"]

    conn = sqlite3.connect(db_path)
    sup_count = conn.execute("SELECT COUNT(*) FROM suppressed_hashes").fetchone()[0]
    conn.close()
    assert sup_count >= 1


def test_bridge_mark_status_expected_key_mismatch(tmp_path, monkeypatch):
    tracker_path, _ = _patch_isolated_data(monkeypatch, tmp_path)
    future_date = (dt.date.today() + dt.timedelta(days=60)).isoformat()

    _export(tracker_path, 88, "first fit", link="https://x.example/first", deadline=future_date, title="First MSc")
    _export(tracker_path, 82, "second fit", link="https://x.example/second", deadline=future_date, title="Second MSc")

    api = Api()
    rows = {r["title"]: r for r in api.list_opportunities({})["rows"]}
    first = rows["First MSc"]
    second = rows["Second MSc"]
    assert first["canonical_key"]
    assert second["canonical_key"]
    assert first["canonical_key"] != second["canonical_key"]

    err = api.mark_opportunity_status(first["id"], "Done", second["canonical_key"])
    assert "error" in err

    after = {r["title"]: r for r in api.list_opportunities({})["rows"]}
    assert set(after) == {"First MSc", "Second MSc"}
    assert after["First MSc"]["status"] == "Active"
    assert after["Second MSc"]["status"] == "Active"


def test_server_multi_instance_isolation():
    class _TaggedApi(_StubApi):
        def __init__(self, tag):
            self.tag = tag

        def whoami(self):
            return {"tag": self.tag}

    srv1, url1 = server.make_server(0, api=_TaggedApi("one"), token="TOKEN_ONE")
    srv2, url2 = server.make_server(0, api=_TaggedApi("two"), token="TOKEN_TWO")
    t1 = threading.Thread(target=srv1.serve_forever, daemon=True)
    t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
    t1.start()
    t2.start()
    base1 = url1.split("/index.html")[0]
    base2 = url2.split("/index.html")[0]
    try:
        assert base1 != base2
        assert _post(base1, "/api/whoami", token="TOKEN_ONE") == (200, {"tag": "one"})
        assert _post(base2, "/api/whoami", token="TOKEN_TWO") == (200, {"tag": "two"})
        assert _post(base1, "/api/whoami", token="TOKEN_TWO")[0] == 401
        assert _post(base2, "/api/whoami", token="TOKEN_ONE")[0] == 401
        host1 = base1.split("://", 1)[1]
        host2 = base2.split("://", 1)[1]
        assert _post(base1, "/api/whoami", token="TOKEN_ONE", host=host2)[0] == 403
        assert _post(base2, "/api/whoami", token="TOKEN_TWO", host=host1)[0] == 403
    finally:
        srv1.shutdown()
        srv2.shutdown()
        srv1.server_close()
        srv2.server_close()


def test_reevaluate_replaces_existing_row(tmp_path):
    path = tmp_path / "tracker.xlsx"
    _export(path, 40, "old")
    _export(path, 90, "new")
    df = pd.read_excel(path)
    assert len(df) == 1 and df.loc[0, "AI Rationale"] == "old"

    _export(path, 90, "new", replace=["https://x.example/msc"])
    df = pd.read_excel(path)
    assert len(df) == 1 and df.loc[0, "AI Rationale"] == "new" and df.loc[0, "Match Score"] == 90


def test_bridge_profiles_rubrics_checklist_review_and_ics(tmp_path, monkeypatch):
    from src.analytics import build_marts
    from src.ai import embed

    tracker_path, db_path = _patch_isolated_data(monkeypatch, tmp_path)
    lake_dir = tmp_path / "lake"
    reports_dir = tmp_path / "data" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(build_marts, "resolve_lake_dir", lambda d=None: lake_dir)
    monkeypatch.setattr(tracker, "REPO_ROOT", tmp_path)

    future_date = (dt.date.today() + dt.timedelta(days=20)).isoformat()
    _export(
        tracker_path,
        92,
        "Fully funded MSc Theoretical Physics fellowship with zero application fee.",
        link="https://x.example/physics-msc",
        deadline=future_date,
        title="MSc Theoretical Physics Fellowship",
    )

    api = Api()

    # Profiles and rubrics
    pr = api.get_profiles()
    assert "error" not in pr
    assert any(p["id"] == "physics_msc_template" for p in pr["profiles"])
    assert any(r["key"] == "sop_review" for r in pr["rubrics"])

    # Analytics & embeddings before build report ready=False cleanly
    assert api.get_analytics()["ready"] is False
    assert api.get_near_duplicates()["ready"] is False
    assert api.semantic_search("theoretical physics")["ready"] is False

    # Build lake + embeddings and query through bridge
    counts = build_marts.export_parquet_lake(db_path=str(db_path), lake_dir=lake_dir)
    assert counts["opportunities"] == 1
    an = api.get_analytics()
    assert an["ready"] is True
    assert len(an["funnel"]) == 1

    embed.build_embedding_index(db_path=str(db_path), lake_dir=lake_dir)
    sr = api.semantic_search("theoretical physics", top_k=5)
    assert sr["ready"] is True
    assert len(sr["results"]) >= 1
    assert sr["results"][0]["title"] == "MSc Theoretical Physics Fellowship"

    nd = api.get_near_duplicates(threshold=0.80, max_pairs=10)
    assert nd["ready"] is True
    assert isinstance(nd["pairs"], list)

    # Checklist & SOP review with input validation
    rows = api.list_opportunities({})["rows"]
    ckey = rows[0]["canonical_key"]
    chk = api.get_checklist(ckey, "physics_msc_template")
    assert "error" not in chk
    assert chk["profile_id"] == "physics_msc_template"
    assert isinstance(chk["readiness_score"], int)

    assert "error" in api.get_checklist(ckey, "../evil")
    assert "error" in api.review_document_text("", ckey, "sop_review")
    assert "error" in api.review_document_text("Draft SOP text", ckey, "../evil")

    rev = api.review_document_text(
        "I am driven by research interest in theoretical physics and completed a thesis with Python simulation.",
        ckey,
        "sop_review",
    )
    assert "error" not in rev
    assert rev["rubric_id"] == "sop_review"
    assert isinstance(rev["overall_score"], float)

    # ICS export + filename traversal guard
    assert "error" in api.export_deadlines_ics(10, [7, 1], "../escape.ics")
    ics = api.export_deadlines_ics(10, [14, 7, 1], "test_deadlines.ics")
    assert ics["ok"] is True
    assert ics["events_written"] == 1
    assert "BEGIN:VCALENDAR" in ics["ics_text"]
    assert (reports_dir / "test_deadlines.ics").exists()
