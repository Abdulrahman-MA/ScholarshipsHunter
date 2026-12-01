"""Offline unit and integration tests for SQLite canonical store and hardening fixes.

All tests are 100% offline and isolated via tmp_path + monkeypatch so live data/
and scholarships_tracker.xlsx are never read or modified.
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import types
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src.core import config as src_config
from src.core import dates, http_client, matcher, queue_store, store
from src.desktop import keys, runner
from src.desktop import server as desktop_server
from src.utils import daily_runner, manual_url_evaluator


def _patch_all_configs(monkeypatch: pytest.MonkeyPatch, **attrs) -> None:
    """Patch config attributes on both src.core.config and core.config if loaded."""
    targets = [src_config]
    core_cfg = sys.modules.get("core.config")
    if core_cfg is not None and core_cfg is not src_config:
        targets.append(core_cfg)
    for cfg in targets:
        for key, val in attrs.items():
            monkeypatch.setattr(cfg, key, val)


# ---------------------------------------------------------------------------
# 1. store.py
# ---------------------------------------------------------------------------


def test_init_store_creates_wal_and_canonical_tables(tmp_path):
    db_path = str(tmp_path / "processed_history.db")
    store.init_store(db_path)

    conn = sqlite3.connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert {
            "opportunities",
            "evaluations",
            "ingest_queue",
            "processed_hashes",
            "suppressed_hashes",
        }.issubset(tables)
    finally:
        conn.close()


def test_bootstrap_from_excel_if_empty_lossless_and_noop_once_populated(tmp_path):
    xlsx_path = tmp_path / "tracker.xlsx"
    db_path = str(tmp_path / "store.db")

    active_rows = [
        {
            "Category": "Green",
            "Title": "CERN Summer Student",
            "Type": "Internship",
            "Deadline": "2027-01-31",
            "Funding": "Fully Funded",
            "Fields": "HEP, Theoretical Physics",
            "Link": "https://home.cern/summer?utm_source=feed",
            "Action Items": "Submit CV and two references",
            "Institution/Country": "CERN, Switzerland",
            "Scraped Date": "2026-11-25",
            "Web Source": "Portal",
            "Match Score": 92,
            "AI Rationale": "Strong HEP fit",
            "Deep Checked": "Yes",
            "Status": "Active",
        }
    ]
    archived_rows = [
        {
            "Category": "Yellow",
            "Title": "OIST Research Internship",
            "Type": "Internship",
            "Deadline": "2027-02-15",
            "Funding": "Fully Funded",
            "Fields": "Physics",
            "Link": "https://admissions.oist.jp/apply",
            "Action Items": "Submitted portal form",
            "Institution/Country": "OIST, Japan",
            "Scraped Date": "2026-11-20",
            "Web Source": "Seed",
            "Match Score": 70,
            "AI Rationale": "Good computational physics match",
            "Deep Checked": "Yes",
            "Status": "Applied",
        }
    ]

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        pd.DataFrame(active_rows).to_excel(writer, sheet_name="Opportunities", index=False)
        pd.DataFrame(archived_rows).to_excel(
            writer, sheet_name="Archive_Done_Applied", index=False
        )

    imported = store.bootstrap_from_excel_if_empty(
        excel_path=str(xlsx_path), db_path=db_path
    )
    assert imported == 2

    active = store.list_opportunities(archived=False, db_path=db_path)
    archived = store.list_opportunities(archived=True, db_path=db_path)
    assert len(active) == 1
    assert len(archived) == 1

    assert active[0]["title"] == "CERN Summer Student"
    assert active[0]["opp_type"] == "Internship"
    assert active[0]["deadline"] == "2027-01-31"
    assert active[0]["funding"] == "Fully Funded"
    assert active[0]["fields"] == "HEP, Theoretical Physics"
    assert active[0]["link"] == "https://home.cern/summer?utm_source=feed"
    assert active[0]["action_items"] == "Submit CV and two references"
    assert active[0]["institution"] == "CERN, Switzerland"
    assert active[0]["scraped_date"] == "2026-11-25"
    assert active[0]["web_source"] == "Portal"
    assert active[0]["match_score"] == 92
    assert active[0]["ai_rationale"] == "Strong HEP fit"
    assert active[0]["deep_checked"] == "Yes"
    assert active[0]["status"] == "Active"
    assert active[0]["archived"] == 0

    assert archived[0]["title"] == "OIST Research Internship"
    assert archived[0]["status"] == "Applied"
    assert archived[0]["archived"] == 1
    assert archived[0]["match_score"] == 70

    # No-op once opportunities table is populated, even with a different Excel file.
    xlsx_other = tmp_path / "tracker_other.xlsx"
    pd.DataFrame(
        [{"Title": "New Row", "Link": "https://example.org/new", "Match Score": 88}]
    ).to_excel(xlsx_other, index=False)
    assert (
        store.bootstrap_from_excel_if_empty(excel_path=str(xlsx_other), db_path=db_path)
        == 0
    )
    assert len(store.list_opportunities(archived=None, db_path=db_path)) == 2


def test_upsert_opportunities_keep_first_vs_replace_and_audit_log(tmp_path):
    db_path = str(tmp_path / "store.db")

    initial = [
        {
            "Title": "ICTP Diploma",
            "Link": "https://www.ictp.it/diploma",
            "Deadline": "2027-01-15",
            "Match Score": 80,
            "AI Rationale": "Initial score",
            "Status": "Active",
        }
    ]
    assert store.upsert_opportunities(initial, evaluator="scraper", db_path=db_path) == 1

    # Keep-first: identical canonical URL with tracking param should NOT overwrite.
    duplicate = [
        {
            "Title": "ICTP Diploma Updated",
            "Link": "https://www.ictp.it/diploma/?utm_medium=email",
            "Deadline": "2027-02-01",
            "Match Score": 99,
            "AI Rationale": "Should not overwrite",
            "Status": "Active",
        }
    ]
    assert (
        store.upsert_opportunities(
            duplicate, allow_overwrite=False, replace_keys=None, evaluator="dup", db_path=db_path
        )
        == 0
    )
    rows = store.list_opportunities(archived=False, db_path=db_path)
    assert len(rows) == 1
    assert rows[0]["match_score"] == 80
    assert rows[0]["ai_rationale"] == "Initial score"

    # Explicit replace_keys overwrites row and appends audit record.
    replaced = [
        {
            "Title": "ICTP Postgraduate Diploma",
            "Link": "https://www.ictp.it/diploma",
            "Deadline": "2027-01-20",
            "Match Score": 90,
            "AI Rationale": "Verified on official page",
            "Status": "Active",
        }
    ]
    assert (
        store.upsert_opportunities(
            replaced,
            replace_keys=["https://www.ictp.it/diploma"],
            evaluator="deep_evaluator",
            db_path=db_path,
        )
        == 1
    )
    rows = store.list_opportunities(archived=False, db_path=db_path)
    assert rows[0]["match_score"] == 90
    assert rows[0]["title"] == "ICTP Postgraduate Diploma"

    # allow_overwrite=True also overwrites and appends audit record.
    overwritten = [
        {
            "Title": "ICTP Postgraduate Diploma",
            "Link": "https://www.ictp.it/diploma",
            "Deadline": "2027-01-20",
            "Match Score": 95,
            "AI Rationale": "Manual re-score",
            "Status": "Active",
        }
    ]
    assert (
        store.upsert_opportunities(
            overwritten,
            allow_overwrite=True,
            evaluator="manual_evaluator",
            db_path=db_path,
        )
        == 1
    )
    rows = store.list_opportunities(archived=False, db_path=db_path)
    assert rows[0]["match_score"] == 95

    conn = sqlite3.connect(db_path)
    try:
        evals = conn.execute(
            "SELECT evaluator, match_score, ai_rationale FROM evaluations ORDER BY id ASC"
        ).fetchall()
    finally:
        conn.close()
    assert evals == [
        ("scraper", 80, "Initial score"),
        ("deep_evaluator", 90, "Verified on official page"),
        ("manual_evaluator", 95, "Manual re-score"),
    ]


def test_update_opportunity_status_archives_suppresses_and_checks_expected_key(tmp_path):
    db_path = str(tmp_path / "store.db")
    store.upsert_opportunities(
        [
            {"Title": "Opp A", "Link": "https://example.org/a", "Match Score": 85},
            {"Title": "Opp B", "Link": "https://example.org/b", "Match Score": 78},
        ],
        db_path=db_path,
    )

    # expected_key mismatch must raise ValueError and leave store untouched.
    with pytest.raises(ValueError, match="Row changed concurrently"):
        store.update_opportunity_status(
            row_id=2,
            status="Applied",
            archive_done=True,
            expected_key="https://example.org/stale-other",
            db_path=db_path,
        )

    active_before = store.list_opportunities(archived=False, db_path=db_path)
    assert [r["status"] for r in active_before] == ["Active", "Active"]
    assert [r["archived"] for r in active_before] == [0, 0]

    # Matching expected_key archives immediately and populates suppressed_hashes.
    res = store.update_opportunity_status(
        row_id=2,
        status="applied",
        archive_done=True,
        expected_key="https://example.org/a",
        db_path=db_path,
    )
    assert res["status"] == "Applied"
    assert res["archived"] is True

    active_after = store.list_opportunities(archived=False, db_path=db_path)
    archived_after = store.list_opportunities(archived=True, db_path=db_path)
    assert [r["title"] for r in active_after] == ["Opp B"]
    assert len(archived_after) == 1
    assert archived_after[0]["title"] == "Opp A"
    assert archived_after[0]["status"] == "Applied"
    assert archived_after[0]["archived"] == 1

    assert queue_store.is_processed_or_suppressed(
        ["https://example.org/a"], db_path=db_path
    )
    conn = sqlite3.connect(db_path)
    try:
        sup_rows = conn.execute("SELECT hash, reason FROM suppressed_hashes").fetchall()
    finally:
        conn.close()
    assert sup_rows
    assert all(reason == "status_applied" for _, reason in sup_rows)


def test_clean_store_and_project_to_excel_preserves_extra_sheets_and_link_fill(tmp_path):
    db_path = str(tmp_path / "store.db")
    xlsx_path = tmp_path / "tracker.xlsx"

    # Pre-seed an existing workbook with a custom extra sheet to verify preservation.
    wb_init = openpyxl.Workbook()
    ws_active = wb_init.active
    ws_active.title = "Opportunities"
    ws_active.append(["Category", "Title", "Link", "Match Score", "Status"])
    ws_notes = wb_init.create_sheet("Custom_Notes")
    ws_notes["A1"] = "Personal Shortlist Notes"
    ws_notes["A2"] = "Reference"
    ws_notes["A2"].hyperlink = "https://notes.example.org/ref"
    wb_init.save(xlsx_path)
    wb_init.close()

    store.upsert_opportunities(
        [
            {
                "Title": "Green Physics",
                "Link": "https://example.org/green",
                "Deadline": "2099-12-31",
                "Match Score": 88,
                "Status": "Active",
            },
            {
                "Title": "Yellow Physics",
                "Link": "https://example.org/yellow",
                "Deadline": "2099-11-30",
                "Match Score": 62,
                "Status": "Active",
            },
            {
                "Title": "Expired Opp",
                "Link": "https://example.org/expired",
                "Deadline": "2020-01-01",
                "Match Score": 82,
                "Status": "Active",
            },
            {
                "Title": "Red Opp",
                "Link": "https://example.org/red",
                "Deadline": "2099-12-31",
                "Match Score": 25,
                "Status": "Active",
            },
            {
                "Title": "Done Opp",
                "Link": "https://example.org/done",
                "Deadline": "2099-12-31",
                "Match Score": 85,
                "Status": "Done",
            },
        ],
        db_path=db_path,
    )

    stats = store.clean_store(today=dt.date(2026, 12, 1), db_path=db_path)
    assert stats["kept"] == 2
    assert stats["removed_stale"] == 1
    assert stats["removed_red"] == 1
    assert stats["archived_done"] == 1

    assert store.project_to_excel(excel_path=str(xlsx_path), db_path=db_path) is True

    wb = openpyxl.load_workbook(xlsx_path)
    try:
        assert "Custom_Notes" in wb.sheetnames
        assert wb["Custom_Notes"]["A1"].value == "Personal Shortlist Notes"
        assert wb["Custom_Notes"]["A2"].hyperlink.target == "https://notes.example.org/ref"

        assert "Archive_Done_Applied" in wb.sheetnames
        assert wb["Archive_Done_Applied"].max_row == 2

        ws = wb[wb.sheetnames[0]]
        assert ws.max_row == 3
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        link_col = headers.index("Link") + 1

        green_link = ws.cell(row=2, column=link_col)
        assert green_link.hyperlink is not None
        assert green_link.hyperlink.target == "https://example.org/green"
        assert green_link.fill.fill_type == "solid"
        assert str(green_link.fill.start_color.rgb).upper().endswith("C6EFCE")
        assert green_link.font.underline == "single"
        assert str(green_link.font.color.rgb).upper().endswith("0563C1")

        yellow_link = ws.cell(row=3, column=link_col)
        assert yellow_link.hyperlink is not None
        assert yellow_link.fill.fill_type == "solid"
        assert str(yellow_link.fill.start_color.rgb).upper().endswith("FFEB9C")
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# 2. queue_store.py
# ---------------------------------------------------------------------------


def test_read_lock_info_parses_pid_tid_timestamp(tmp_path):
    lock_file = tmp_path / "sample.lock"
    lock_file.write_text("4321:987654:1733030000.75", encoding="utf-8")
    pid, ts = queue_store._read_lock_info(str(lock_file))
    assert pid == 4321
    assert ts == pytest.approx(1733030000.75)

    # Legacy 2-part token "{pid}:{ts}" still parses cleanly.
    lock_file.write_text("1234:1733030111.5", encoding="utf-8")
    pid2, ts2 = queue_store._read_lock_info(str(lock_file))
    assert pid2 == 1234
    assert ts2 == pytest.approx(1733030111.5)


def test_load_backlog_quarantines_corrupt_json_and_raises(tmp_path):
    backlog_path = tmp_path / "scraped_backlog.json"
    backlog_path.write_text("{corrupt json payload", encoding="utf-8")

    with pytest.raises(ValueError, match="Corrupt backlog JSON quarantined"):
        queue_store.load_backlog(str(backlog_path))

    assert not backlog_path.exists()
    quarantined = list(tmp_path.glob("scraped_backlog.json.corrupt.*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{corrupt json payload"

    # Non-list JSON is also quarantined rather than returning [].
    backlog_path.write_text('{"unexpected": "object"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Backlog JSON must be a list; quarantined"):
        queue_store.load_backlog(str(backlog_path))
    assert len(list(tmp_path.glob("scraped_backlog.json.corrupt.*"))) == 2


# ---------------------------------------------------------------------------
# 3. matcher.py
# ---------------------------------------------------------------------------


def test_clean_scholarship_text_strips_noise_while_preserving_official_links():
    raw = (
        "CERN Theoretical Physics Fellowship 2027\n"
        "Fully funded 2-year fellowship in Geneva.\n"
        "Share this:\nFacebook Twitter\n"
        "Leave a Reply\nYour email address will not be published.\nComment *\n"
        "Related Posts\n1. Random Unrelated Scholarship\n"
        "[Official & External Links]:\nhttps://careers.cern/fellowship\n"
    )
    cleaned = matcher.clean_scholarship_text(raw)
    assert "CERN Theoretical Physics Fellowship 2027" in cleaned
    assert "Fully funded 2-year fellowship in Geneva." in cleaned
    assert "Leave a Reply" not in cleaned
    assert "Comment *" not in cleaned
    assert "Related Posts" not in cleaned
    assert "Random Unrelated Scholarship" not in cleaned
    assert "[Official & External Links]:" in cleaned
    assert "https://careers.cern/fellowship" in cleaned


def _valid_extraction_json(title: str = "CERN Fellowship") -> str:
    return json.dumps(
        {
            "match_score": 88,
            "category": "Green",
            "opportunity_title": title,
            "opportunity_type": "Fellowship",
            "institution_or_country": "CERN, Switzerland",
            "deadline": "2027-03-01",
            "funding_status": "Fully Funded",
            "fields_of_study": ["Theoretical Physics"],
            "application_link": "https://careers.cern/fellowship",
            "reasoning": "Matches theoretical physics and is fully funded.",
            "action_items": "Prepare research statement.",
        }
    )


def test_evaluate_with_gemini_skips_404_and_halts_on_401(monkeypatch):
    monkeypatch.setattr(matcher.config, "GEMINI_MODELS", ["gemini-missing", "gemini-ok"])

    called_models: list[str] = []

    class FakeModels404ThenOk:
        def generate_content(self, model, contents, config):
            called_models.append(model)
            if model == "gemini-missing":
                raise RuntimeError("404 NOT_FOUND: models/gemini-missing is not found")
            return types.SimpleNamespace(text=_valid_extraction_json("Recovered Model"))

    monkeypatch.setattr(
        matcher.genai,
        "Client",
        lambda api_key: types.SimpleNamespace(models=FakeModels404ThenOk()),
    )

    opp, err = matcher.evaluate_with_gemini("Physics scholarship", "fake-key", max_retries=2)
    assert err is None
    assert opp is not None
    assert opp.opportunity_title == "Recovered Model"
    assert called_models == ["gemini-missing", "gemini-ok"]

    # Now verify 401 / API_KEY_INVALID halts immediately without trying next model or retrying.
    called_401: list[str] = []

    class FakeModels401:
        def generate_content(self, model, contents, config):
            called_401.append(model)
            raise RuntimeError("401 UNAUTHENTICATED: API_KEY_INVALID")

    monkeypatch.setattr(
        matcher.genai,
        "Client",
        lambda api_key: types.SimpleNamespace(models=FakeModels401()),
    )

    opp2, err2 = matcher.evaluate_with_gemini("Physics scholarship", "bad-key", max_retries=3)
    assert opp2 is None
    assert err2 is not None and "API_KEY_INVALID" in err2
    assert called_401 == ["gemini-missing"]


def test_evaluate_opportunity_no_exhausted_on_validation_error_and_honors_allow_ollama(monkeypatch):
    monkeypatch.setattr(matcher.config, "USE_OLLAMA", True)
    monkeypatch.setattr(matcher, "HAS_GROQ", True)
    monkeypatch.setattr(matcher, "get_groq_keys", lambda: ["gsk_key_one", "gsk_key_two"])
    monkeypatch.setattr(matcher, "get_gemini_keys", lambda: [])

    ollama_called = []
    monkeypatch.setattr(
        matcher,
        "evaluate_with_ollama",
        lambda *a, **kw: ollama_called.append(True) or (None, "should not run"),
    )

    groq_calls = []

    def fake_groq(message_text, api_key, max_retries=2):
        groq_calls.append(api_key)
        return None, "1 validation error for OpportunityExtraction: invalid JSON field"

    monkeypatch.setattr(matcher, "evaluate_with_groq", fake_groq)

    opp, err = matcher.evaluate_opportunity(
        "Theoretical physics MSc fellowship details.",
        max_retries=1,
        allow_ollama=False,
    )
    assert opp is None
    assert err is not None
    assert "exhausted" not in err.lower()
    assert "validation error" in err.lower()
    assert ollama_called == []
    assert groq_calls == ["gsk_key_one"]  # Deterministic error does not burn remaining keys
    assert matcher.config.USE_OLLAMA is True  # Never mutated


# ---------------------------------------------------------------------------
# 4. dates.py
# ---------------------------------------------------------------------------


def test_normalize_deadline_closed_and_scraped_date_no_rollover():
    assert dates.normalize_deadline("Closed (was 2025-12-01)") == "Closed"
    assert dates.normalize_deadline("Rolling - now closed") == "Closed"

    scraped = dates.normalize_scraped_date("Nov 20", fallback=dt.date(2026, 12, 1))
    assert scraped == "2026-11-20"
    assert not scraped.startswith("2027-")


# ---------------------------------------------------------------------------
# 5. http_client.py & manual_url_evaluator.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8080/x",
    ],
)
def test_validate_public_http_url_blocks_disallowed_targets(bad_url):
    with pytest.raises(ValueError):
        http_client.validate_public_http_url(bad_url, allow_loopback=False)


def test_evaluate_manual_url_blocks_loopback_cleanly(monkeypatch):
    fetched = []
    monkeypatch.setattr(
        manual_url_evaluator.http_client,
        "fetch_url",
        lambda *a, **kw: fetched.append(a),
    )
    rc = manual_url_evaluator.evaluate_manual_url("http://127.0.0.1:8080/x")
    assert rc == 1
    assert fetched == []


# ---------------------------------------------------------------------------
# 6. src/main.py
# ---------------------------------------------------------------------------


def test_main_backlog_flushes_valid_quarantines_dlq_and_preserves_exhausted(
    tmp_path, monkeypatch
):
    import src.main as main_mod

    db_path = str(tmp_path / "processed_history.db")
    excel_path = str(tmp_path / "scholarships_tracker.xlsx")
    backlog_path = str(tmp_path / "scraped_backlog.json")
    dlq_path = str(tmp_path / "dead_letter_queue.jsonl")

    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(tmp_path),
        PROCESSED_SQLITE_DB=db_path,
        OUTPUT_EXCEL_FILE=excel_path,
        BACKLOG_FILE=backlog_path,
        DLQ_FILE=dlq_path,
    )
    monkeypatch.setattr(main_mod.config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(main_mod.config, "PROCESSED_SQLITE_DB", db_path)
    monkeypatch.setattr(main_mod.config, "OUTPUT_EXCEL_FILE", excel_path)
    monkeypatch.setattr(main_mod.config, "BACKLOG_FILE", backlog_path)
    monkeypatch.setattr(main_mod.config, "DLQ_FILE", dlq_path)

    long_padding = " ".join(["physics"] * 85)
    items = [
        {
            "source": "Portal",
            "link": "https://example.org/valid-opp",
            "title": "Valid Physics MSc",
            "text": f"VALID_ITEM {long_padding}",
            "scraped_date": "2026-12-01",
        },
        {
            "source": "Portal",
            "link": "https://example.org/bad-content",
            "title": "Corrupt Content",
            "text": f"BAD_ITEM {long_padding}",
            "scraped_date": "2026-12-01",
        },
        {
            "source": "Portal",
            "link": "https://example.org/transient-exhausted",
            "title": "Transient Item",
            "text": f"EXHAUSTED_ITEM {long_padding}",
            "scraped_date": "2026-12-01",
        },
        {
            "source": "Portal",
            "link": "https://example.org/untouched-item",
            "title": "Untouched Item",
            "text": f"UNTOUCHED_ITEM {long_padding}",
            "scraped_date": "2026-12-01",
        },
    ]
    queue_store.save_backlog(items, backlog_path=backlog_path)

    def fake_evaluate(eval_text: str):
        if "VALID_ITEM" in eval_text:
            opp = matcher.OpportunityExtraction(
                match_score=90,
                category="Green",
                opportunity_title="Valid Physics MSc",
                opportunity_type="MSc",
                institution_or_country="LMU Munich, Germany",
                deadline="2099-03-01",
                funding_status="Fully Funded",
                fields_of_study=["Theoretical Physics"],
                application_link="https://example.org/valid-opp",
                reasoning="Great physics match.",
                action_items="Prepare transcripts.",
            )
            return opp, None
        if "BAD_ITEM" in eval_text:
            return None, "1 validation error for OpportunityExtraction: invalid schema"
        if "EXHAUSTED_ITEM" in eval_text:
            return None, "All Groq and Gemini API keys exhausted."
        raise AssertionError("Untouched item must not be evaluated after transient exhaustion")

    monkeypatch.setattr(main_mod, "evaluate_opportunity", fake_evaluate)
    monkeypatch.setattr(main_mod.time, "sleep", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["main.py", "--mode", "backlog"])

    rc = main_mod.main()
    assert rc == 0

    # Valid item flushed to Excel and marked in processed_hashes.
    assert Path(excel_path).exists()
    df = pd.read_excel(excel_path, keep_default_na=False)
    assert list(df["Link"]) == ["https://example.org/valid-opp"]
    assert queue_store.is_processed_or_suppressed(
        ["https://example.org/valid-opp"], db_path=db_path
    )

    # Deterministic error quarantined to DLQ_FILE.
    dlq_lines = Path(dlq_path).read_text(encoding="utf-8").strip().splitlines()
    assert len(dlq_lines) == 1
    dlq_rec = json.loads(dlq_lines[0])
    assert dlq_rec["link"] == "https://example.org/bad-content"
    assert "validation error" in dlq_rec["error_reason"]

    # Transient exhausted item + untouched item remain preserved in backlog.
    remaining = queue_store.load_backlog(backlog_path=backlog_path)
    assert [r["link"] for r in remaining] == [
        "https://example.org/transient-exhausted",
        "https://example.org/untouched-item",
    ]


# ---------------------------------------------------------------------------
# 7. daily_runner.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "step2_rc, step3_rc, expected_rc",
    [
        (2, 0, 2),
        (0, 3, 3),
    ],
)
def test_daily_runner_step2_or_step3_failure_prevents_last_run_write(
    tmp_path, monkeypatch, step2_rc, step3_rc, expected_rc
):
    _patch_all_configs(monkeypatch, DATA_DIR=str(tmp_path))
    monkeypatch.setattr(daily_runner.config, "DATA_DIR", str(tmp_path))

    def fake_run(cmd, cwd=None, env=None, timeout=None):
        script = cmd[1] if len(cmd) > 1 else ""
        if script.endswith("run_all.py"):
            return subprocess.CompletedProcess(cmd, 0)
        if script.endswith("deep_evaluator.py"):
            return subprocess.CompletedProcess(cmd, step2_rc)
        if script.endswith("clean_excel.py"):
            return subprocess.CompletedProcess(cmd, step3_rc)
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(daily_runner.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["daily_runner.py"])

    rc = daily_runner.main()
    assert rc == expected_rc
    assert not (tmp_path / "last_daily_run.txt").exists()


# ---------------------------------------------------------------------------
# 8. server.py, keys.py, runner.py
# ---------------------------------------------------------------------------


def _raw_http(port: int, payload: bytes) -> tuple[int, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    status_code = int(status_line.split()[1])
    return status_code, body


def test_server_auth_before_oversized_body_disables_dir_listing_and_keeps_query(
    tmp_path, monkeypatch
):
    ui_dir = tmp_path / "ui"
    (ui_dir / "subdir").mkdir(parents=True)
    monkeypatch.setattr(desktop_server, "UI_DIR", ui_dir)

    class DummyApi:
        def get_status(self):
            return {"running": [], "ok": True}

    srv, _ = desktop_server.make_server(
        port=0, api=DummyApi(), token="secret-hunter-token"
    )
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # Bad Host + oversized Content-Length with 0 body bytes -> immediate 403.
        req_bad_host = (
            f"POST /api/get_status HTTP/1.1\r\n"
            f"Host: evil.example:{port}\r\n"
            f"Content-Length: 99999999\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _raw_http(port, req_bad_host)
        assert code == 403

        # Wrong token + oversized Content-Length with 0 body bytes -> immediate 401.
        req_bad_tok = (
            f"POST /api/get_status HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"X-Hunter-Token: wrong-token\r\n"
            f"Content-Length: 99999999\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _raw_http(port, req_bad_tok)
        assert code == 401

        # Directory without index.html -> 403 (directory listing disabled).
        req_dir = (
            f"GET /subdir/ HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        code, body = _raw_http(port, req_dir)
        assert code == 403
        assert json.loads(body)["error"] == "Directory listing disabled"

        # Query string on /api/get_status?foo=1 still dispatches cleanly.
        post_body = b'{"args": []}'
        req_ok = (
            f"POST /api/get_status?foo=1 HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"X-Hunter-Token: secret-hunter-token\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(post_body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + post_body
        code, body = _raw_http(port, req_ok)
        assert code == 200
        assert json.loads(body) == {"running": [], "ok": True}
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_keys_probe_maps_http_exception_to_unreachable():
    def disconnected_opener(req, timeout=10):
        raise http.client.RemoteDisconnected("Remote end closed connection without response")

    status = keys.probe("groq", "gsk_dummy_key", opener=disconnected_opener)
    assert status == keys.UNREACHABLE


def test_runner_validate_args_rejects_unicode_digit_and_corner_per_page_over_100():
    corner_task = runner.TASKS["corner"]
    with pytest.raises(ValueError):
        runner.validate_args(corner_task, {"pages": "²", "per_page": "50"})

    with pytest.raises(ValueError):
        runner.validate_args(corner_task, {"pages": "2", "per_page": "101"})

    assert runner.validate_args(corner_task, {"pages": "2", "per_page": "100"}) == {
        "pages": "2",
        "per_page": "100",
    }
