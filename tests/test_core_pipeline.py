import datetime as dt
import http.server
import json
import multiprocessing
import os
import sqlite3
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core import config, dates, exporter, http_client, matcher, queue_store
from utils import clean_excel, reconcile_db


def _mp_append_worker(backlog_path: str, worker_id: int, count: int) -> int:
    items = [
        {
            "source": f"proc-{worker_id}",
            "link": f"https://example.org/sch/{worker_id}-{i}",
            "title": f"Scholarship {worker_id}-{i}",
            "text": f"Full details for scholarship {worker_id} item {i} in physics.",
            "scraped_date": "2026-12-01",
        }
        for i in range(count)
    ]
    return queue_store.append_to_backlog(items, backlog_path=backlog_path)


REF_DATE = dt.date(2026, 12, 1)


@pytest.mark.parametrize(
    "raw, prefer_month_first, expected",
    [
        ("2026-12-15", False, "2026-12-15"),
        ("2026/12/15", False, "2026-12-15"),
        ("2026.12.15", False, "2026-12-15"),
        ("2026-12-01T14:30:00Z", False, "2026-12-01"),
        ("15 December 2026", False, "2026-12-15"),
        ("15th Dec 2026", False, "2026-12-15"),
        ("1st January 2027", False, "2027-01-01"),
        ("2nd Feb, 2027", False, "2027-02-02"),
        ("3rd Mar 2027", False, "2027-03-03"),
        ("Dec 15, 2026", False, "2026-12-15"),
        ("Sept. 3, 2026", False, "2026-09-03"),
        ("Tue, 15 Dec 2026 10:00:00 +0000", False, "2026-12-15"),
        ("31/12/2026", False, "2026-12-31"),
        ("31/12/2026", True, "2026-12-31"),
        ("12/31/2026", False, "2026-12-31"),
        ("15.12.2026", False, "2026-12-15"),
        ("15-12-2026", False, "2026-12-15"),
        ("03/04/2027", False, "2027-04-03"),
        ("03/04/2027", True, "2027-03-04"),
        ("15/12/26", False, "2026-12-15"),
        ("Jan 15", False, "2027-01-15"),
        ("15 January", False, "2027-01-15"),
        ("Dec 20", False, "2026-12-20"),
        ("Nov-Dec", False, "2026-12-31"),
        ("Jan-Feb", False, "2027-02-28"),
        ("May - June 2027", False, "2027-06-30"),
        ("March 2027", False, "2027-03-31"),
        (dt.date(2027, 4, 15), False, "2027-04-15"),
        (dt.datetime(2026, 12, 25, 23, 59), False, "2026-12-25"),
        (pd.Timestamp("2027-05-20"), False, "2027-05-20"),
        ("Deadline: 15 Dec 2026 (or until filled)", False, "2026-12-15"),
        ("Rolling", False, "Rolling"),
        ("Ongoing", False, "Rolling"),
        ("Open all year round", False, "Rolling"),
        ("Anytime", False, "Rolling"),
        ("Continuous applications", False, "Rolling"),
        ("Closed", False, "Closed"),
        ("Expired", False, "Closed"),
        ("Applications are closed", False, "Closed"),
        ("Deadline has passed", False, "Closed"),
        ("TBA", False, "Unspecified"),
        ("TBD", False, "Unspecified"),
        ("N/A", False, "Unspecified"),
        ("Check Portal", False, "Unspecified"),
        ("Check website", False, "Unspecified"),
        ("", False, "Unspecified"),
        (None, False, "Unspecified"),
        (pd.NaT, False, "Unspecified"),
        (float("nan"), False, "Unspecified"),
        ("1999-12-31", False, "Unspecified"),
        ("2101-01-01", False, "Unspecified"),
        ("2026-02-30", False, "Unspecified"),
    ],
)
def test_normalize_deadline_25_plus_formats(raw, prefer_month_first, expected):
    assert dates.normalize_deadline(raw, reference_date=REF_DATE, prefer_month_first=prefer_month_first) == expected


def test_normalize_scraped_date():
    assert dates.normalize_scraped_date("2026-11-30", fallback=REF_DATE) == "2026-11-30"
    assert dates.normalize_scraped_date("15 Dec 2026", fallback=REF_DATE) == "2026-12-15"
    assert dates.normalize_scraped_date(None, fallback=REF_DATE) == "2026-12-01"
    assert dates.normalize_scraped_date("Check Portal", fallback=REF_DATE) == "2026-12-01"


def test_is_deadline_expired_and_slug_years_ignored():
    assert dates.is_deadline_expired("2026-11-30", today=REF_DATE) is True
    assert dates.is_deadline_expired("30 Nov 2026", today=REF_DATE) is True
    assert dates.is_deadline_expired("Closed", today=REF_DATE) is True
    assert dates.is_deadline_expired("Applications closed", today=REF_DATE) is True
    assert dates.is_deadline_expired("2026-12-01", today=REF_DATE) is False
    assert dates.is_deadline_expired("2026-12-02", today=REF_DATE) is False
    assert dates.is_deadline_expired("2027-03-15", today=REF_DATE) is False
    assert dates.is_deadline_expired("Rolling", today=REF_DATE) is False
    assert dates.is_deadline_expired("Unspecified", today=REF_DATE) is False

    slug_text = "https://example.com/2024-stamps-scholarship-cycle-2027-entry/"
    assert dates.parse_deadline(slug_text, reference_date=REF_DATE) is None
    assert dates.normalize_deadline(slug_text, reference_date=REF_DATE) == "Unspecified"
    assert dates.is_deadline_expired(slug_text, today=REF_DATE) is False


def test_canonicalize_url_and_shortener_detection():
    assert (
        http_client.canonicalize_url(
            "  HTTPS://Example.COM:443/scholarships/physics/?utm_source=fb&fbclid=123&page=2&mc_cid=abc#apply  "
        )
        == "https://example.com/scholarships/physics?page=2"
    )
    assert http_client.canonicalize_url("http://example.com:80/") == "http://example.com/"
    assert http_client.canonicalize_url("") == ""

    for s_url in [
        "https://tinyurl.com/commonwealth-shared-awards",
        "https://bit.ly/abc123",
        "https://www.t.co/xyz",
        "https://cutt.ly/test",
        "https://rb.gy/test",
        "https://is.gd/test",
        "https://ow.ly/test",
        "https://buff.ly/test",
        "https://shorturl.at/test",
        "https://lnkd.in/test",
    ]:
        assert http_client.is_shortener_url(s_url) is True

    assert http_client.is_shortener_url("https://scholarshipscorner.website/post/") is False
    assert http_client.is_shortener_url("not-a-url") is False


def test_extract_article_content_and_links():
    html = """
    <html>
      <head><title>Site Title</title></head>
      <body>
        <nav><a href="/about">About</a><a href="/category/masters/">Masters</a></nav>
        <article>
          <h1>University of Twente Scholarship 2027</h1>
          <div class="entry-content">
            <p>Fully funded MSc scholarship in Physics and Applied Sciences.</p>
            <a href="https://wa.me/123456">Join WhatsApp</a>
            <a href="https://chat.whatsapp.com/abc">WhatsApp Group</a>
            <a href="https://t.me/channel">Telegram</a>
            <a href="https://facebook.com/share">Facebook</a>
            <a href="https://x.com/share">Twitter</a>
            <a href="https://linkedin.com/company/x">LinkedIn</a>
            <a href="https://play.google.com/store/apps/details?id=x">App</a>
            <a href="mailto:info@example.com">Email</a>
            <a href="javascript:void(0)">JS</a>
            <a href="/cdn-cgi/l/email-protection">CF</a>
            <a href="https://exampleblog.com/other-scholarship-2027/">Other Award</a>
            <a href="https://exampleblog.com/tag/netherlands/">Tag</a>
            <a href="https://exampleblog.com/wp-admin/">Admin</a>
            <a href="https://exampleblog.com/online-courses/">Courses</a>
            <a href="https://partner.com/info">Partner Info</a>
            <a href="https://www.utwente.nl/en/education/scholarship-finder/uts/">Apply on Official Portal</a>
          </div>
        </article>
        <footer><p>Copyright footer noise</p></footer>
        <script>var secretNoise = 1;</script>
      </body>
    </html>
    """
    res = http_client.extract_article_content_and_links(
        html, "https://exampleblog.com/utwente-2027/"
    )
    assert res["title"] == "University of Twente Scholarship 2027"
    assert "secretNoise" not in res["text"]
    assert "Copyright footer noise" not in res["text"]
    assert "https://www.utwente.nl/en/education/scholarship-finder/uts" in res["official_links"]
    assert res["official_links"][0] == "https://www.utwente.nl/en/education/scholarship-finder/uts"
    assert all(
        bad not in link
        for link in res["official_links"] + res["internal_scholarship_links"]
        for bad in ("wa.me", "whatsapp.com", "t.me", "facebook.com", "x.com", "linkedin.com", "play.google.com", "cdn-cgi")
    )
    assert res["internal_scholarship_links"] == ["https://exampleblog.com/other-scholarship-2027"]
    assert "[Official & External Links]:" in res["text"]


def test_fetch_url_and_fetch_json_follow_redirects():
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path == "/short":
                self.send_response(302)
                self.send_header("Location", "/final")
                self.end_headers()
            elif self.path == "/final":
                payload = json.dumps({"ok": True, "item": "physics"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        final_url, body, status = http_client.fetch_url(
            f"{base}/short", timeout=5.0, allow_loopback=True
        )
        assert status == 200
        assert final_url.endswith("/final")
        assert json.loads(body)["item"] == "physics"

        j_url, data = http_client.fetch_json(
            f"{base}/short", timeout=5.0, allow_loopback=True
        )
        assert j_url.endswith("/final")
        assert data == {"ok": True, "item": "physics"}
    finally:
        srv.shutdown()
        srv.server_close()


def test_queue_store_db_hashes_and_suppression(tmp_path):
    db_path = str(tmp_path / "processed.db")
    queue_store.init_db(db_path)

    conn = sqlite3.connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"processed_hashes", "suppressed_hashes"} <= tables
    finally:
        conn.close()

    url_variant_a = "https://Portal.Example.org/grants/astro/?utm_source=rss"
    url_variant_b = "https://portal.example.org/grants/astro"
    assert queue_store.get_hash(url_variant_a) == queue_store.get_hash(url_variant_b)

    queue_store.mark_processed([url_variant_a], db_path=db_path)
    assert queue_store.is_processed_or_suppressed([url_variant_b], db_path=db_path) is True
    assert queue_store.is_processed_or_suppressed(["https://portal.example.org/grants/other"], db_path=db_path) is False

    queue_store.mark_suppressed(["https://portal.example.org/grants/expired/"], reason="expired", db_path=db_path)
    assert queue_store.is_processed_or_suppressed(["https://portal.example.org/grants/expired"], db_path=db_path) is True


def test_queue_store_file_lock_stale_vs_live(tmp_path):
    lock_path = str(tmp_path / "test.lock")
    Path(lock_path).write_text("99999999:1.0", encoding="utf-8")
    with queue_store.acquire_file_lock(lock_path, timeout=2.0):
        assert os.path.exists(lock_path)
    assert not os.path.exists(lock_path)

    Path(lock_path).write_text(f"{os.getpid()}:9999999999.0", encoding="utf-8")
    with pytest.raises(TimeoutError):
        with queue_store.acquire_file_lock(lock_path, timeout=0.2):
            pass


def test_queue_store_concurrent_threads_and_processes_zero_loss(tmp_path):
    backlog_threads = str(tmp_path / "backlog_threads.json")

    def thread_worker(tid: int) -> int:
        batch = [
            {
                "source": f"thread-{tid}",
                "link": f"https://example.org/t/{tid}/{i}?utm_source=feed",
                "title": f"Award {tid}-{i}",
                "text": f"Thread {tid} scholarship {i} theoretical physics full funding.",
                "scraped_date": "2026-12-01",
            }
            for i in range(20)
        ]
        return queue_store.append_to_backlog(batch, backlog_path=backlog_threads)

    with ThreadPoolExecutor(max_workers=6) as pool:
        added_counts = list(pool.map(thread_worker, range(6)))

    assert sum(added_counts) == 120
    loaded = queue_store.load_backlog(backlog_threads)
    assert len(loaded) == 120

    removed = queue_store.remove_from_backlog(["https://example.org/t/0/0"], backlog_path=backlog_threads)
    assert removed == 1
    assert len(queue_store.load_backlog(backlog_threads)) == 119

    backlog_procs = str(tmp_path / "backlog_procs.json")
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(processes=4) as pool:
        proc_counts = pool.starmap(_mp_append_worker, [(backlog_procs, wid, 15) for wid in range(4)])

    assert sum(proc_counts) == 60
    assert len(queue_store.load_backlog(backlog_procs)) == 60


def _make_opp(
    title: str,
    link: str,
    score: int = 85,
    deadline: str = "2027-01-15",
    inst: str = "CERN",
):
    return types.SimpleNamespace(
        category="Green" if score >= 75 else ("Yellow" if score >= 50 else "Red"),
        opportunity_title=title,
        opportunity_type="MSc",
        deadline=deadline,
        funding_status="Fully Funded",
        fields_of_study=["Physics", "Astrophysics"],
        application_link=link,
        action_items="Apply online",
        institution_or_country=inst,
        match_score=score,
        reasoning="Strong fit.",
    )


def test_exporter_dedup_unspecified_links_pending_csv_and_archive_preservation(tmp_path, monkeypatch):
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    backup_csv = tmp_path / "data" / "pending_exports.csv"

    assert exporter.export_to_excel([], str(excel_path)) is False

    wb = openpyxl.Workbook()
    ws_active = wb.active
    ws_active.title = "Sheet1"
    ws_active.append(exporter.COLUMN_ORDER)
    ws_active.append(
        [
            "Green",
            "Existing Award",
            "MSc",
            "2027-02-01",
            "Fully Funded",
            "Physics",
            "https://uni.edu/existing/",
            "Prepare SOP",
            "ETH Zurich",
            "2026-11-20",
            "Portal Submission",
            90,
            "Great fit",
            "Yes",
            "Active",
        ]
    )
    ws_arch = wb.create_sheet(title="Archive_Done_Applied")
    ws_arch.append(exporter.COLUMN_ORDER)
    ws_arch.append(
        [
            "Green",
            "Applied Fellowship",
            "Fellowship",
            "2027-01-10",
            "Fully Funded",
            "Astrophysics",
            "https://cern.ch/fellowship",
            "Submitted",
            "CERN",
            "2026-11-15",
            "OpportunityGenie",
            92,
            "Already applied",
            "Yes",
            "Applied",
        ]
    )
    ws_arch.cell(row=2, column=7).hyperlink = "https://cern.ch/fellowship"
    wb.save(excel_path)
    wb.close()

    items = [
        {
            "opp": _make_opp("Existing Award Duplicate", "https://UNI.EDU/existing?utm_source=x", score=80),
            "msg": {"source": "PortalFeed", "text": "x" * 600, "scraped_date": "2026-12-01"},
        },
        {
            "opp": _make_opp("Award Alpha", "Unspecified", score=86, inst="University A"),
            "msg": {"source": "PortalFeed", "text": "y" * 600, "scraped_date": "2026-12-01"},
        },
        {
            "opp": _make_opp("Award Beta", "Unspecified", score=82, inst="University B"),
            "msg": {"source": "PortalFeed", "text": "z" * 600, "scraped_date": "2026-12-01"},
        },
        {
            "opp": _make_opp("Award Alpha", "Unspecified", score=86, inst="University A"),
            "msg": {"source": "PortalFeed", "text": "dup", "scraped_date": "2026-12-01"},
        },
    ]

    assert exporter.export_to_excel(items, str(excel_path)) is True

    wb_after = openpyxl.load_workbook(excel_path)
    try:
        assert "Archive_Done_Applied" in wb_after.sheetnames
        arch_rows = list(wb_after["Archive_Done_Applied"].iter_rows(values_only=True))
        assert len(arch_rows) == 2
        assert arch_rows[1][1] == "Applied Fellowship"
        assert wb_after["Archive_Done_Applied"].cell(row=2, column=7).hyperlink.target == "https://cern.ch/fellowship"
    finally:
        wb_after.close()

    df_active = pd.read_excel(excel_path, sheet_name=0, keep_default_na=False)
    assert list(df_active.columns[: len(exporter.COLUMN_ORDER)]) == exporter.COLUMN_ORDER
    titles = list(df_active["Title"])
    assert titles == ["Existing Award", "Award Alpha", "Award Beta"]
    assert list(df_active["Status"]) == ["Active", "Active", "Active"]

    monkeypatch.setattr(exporter.time, "sleep", lambda *_: None)
    with mock.patch("pandas.DataFrame.to_excel", side_effect=PermissionError("locked")):
        assert (
            exporter.export_to_excel(
                [{"opp": _make_opp("Pending One", "https://uni.edu/p1"), "msg": {"text": "p1"}}],
                str(excel_path),
            )
            is True
        )
        assert (
            exporter.export_to_excel(
                [{"opp": _make_opp("Pending Two", "https://uni.edu/p2"), "msg": {"text": "p2"}}],
                str(excel_path),
            )
            is True
        )

    assert backup_csv.exists()
    pending_df = pd.read_csv(backup_csv, keep_default_na=False)
    assert set(pending_df["Title"]) == {"Pending One", "Pending Two"}

    assert (
        exporter.export_to_excel(
            [{"opp": _make_opp("Fresh Three", "https://uni.edu/p3"), "msg": {"text": "p3"}}],
            str(excel_path),
        )
        is True
    )
    assert not backup_csv.exists()
    df_final = pd.read_excel(excel_path, sheet_name=0, keep_default_na=False)
    assert {"Pending One", "Pending Two", "Fresh Three"} <= set(df_final["Title"])


def test_matcher_pydantic_normalization_prompt_and_link_preservation():
    opp_green = matcher.OpportunityExtraction(
        match_score=115,
        category="Red",
        opportunity_title="ICTP Diploma",
        opportunity_type="Postgraduate Diploma",
        institution_or_country="ICTP, Italy",
        deadline="15th Dec 2026",
        funding_status="Fully Funded",
        fields_of_study=["High Energy Physics"],
        application_link="https://www.ictp.it/diploma",
        reasoning="Strong fit.",
        action_items="Apply",
    )
    assert opp_green.match_score == 100
    assert opp_green.category == "Green"
    assert opp_green.deadline == "2026-12-15"

    opp_yellow = matcher.OpportunityExtraction(
        match_score=65,
        category="Green",
        opportunity_title="STEM Grant",
        opportunity_type="MSc",
        institution_or_country="Germany",
        deadline="open all year",
        funding_status="Partially Funded",
        fields_of_study=["Physics"],
        application_link="https://example.de/grant",
        reasoning="Partial funding.",
        action_items="Verify stipend",
    )
    assert opp_yellow.category == "Yellow"
    assert opp_yellow.deadline == "Rolling"

    opp_red = matcher.OpportunityExtraction(
        match_score=-10,
        category="Green",
        opportunity_title="Accounting Award",
        opportunity_type="MSc",
        institution_or_country="UK",
        deadline="Applications closed",
        funding_status="Self Funded",
        fields_of_study=["Accounting"],
        application_link="TBD",
        reasoning="Unrelated field.",
        action_items="Skip",
    )
    assert opp_red.match_score == 0
    assert opp_red.category == "Red"
    assert opp_red.deadline == "Closed"

    long_article = (
        ("Quantum field theory fellowship details. " * 400)
        + "\n\n[Official & External Links]:\nhttps://official.uni.edu/apply"
    )
    cleaned = matcher.clean_scholarship_text(long_article, max_chars=2000)
    assert len(cleaned) <= 2000
    assert "https://official.uni.edu/apply" in cleaned

    prompt = matcher.build_evaluation_prompt("Sample scholarship text", include_schema=True)
    assert "YYYY-MM-DD" in prompt
    assert "direct-entry" in prompt.lower()
    assert "application_link" in prompt


def test_clean_excel_and_reconcile_preserve_archive_and_suppressed_hashes(tmp_path, monkeypatch):
    db_path = tmp_path / "processed.db"
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    backlog_path = tmp_path / "scraped_backlog.json"

    monkeypatch.setattr(config, "PROCESSED_SQLITE_DB", str(db_path))
    monkeypatch.setattr(config, "OUTPUT_EXCEL_FILE", str(excel_path))
    monkeypatch.setattr(config, "BACKLOG_FILE", str(backlog_path))
    queue_store.init_db(str(db_path))

    cols = exporter.COLUMN_ORDER
    rows = [
        ["Green", "Keep Physics MSc", "MSc", "2027-03-01", "Fully Funded", "Physics", "https://uni.edu/keep", "Apply", "ETH", "2026-11-30", "PortalFeed", 90, "Fit", "Yes", "Active"],
        ["Green", "Keep Duplicate", "MSc", "2027-03-01", "Fully Funded", "Physics", "https://UNI.EDU/keep/?utm_source=x", "Apply", "ETH", "2026-11-30", "PortalFeed", 90, "Fit", "Yes", "Active"],
        ["Green", "Expired Award", "MSc", "2026-11-15", "Fully Funded", "Physics", "https://uni.edu/expired", "Apply", "TU Delft", "2026-10-01", "PortalFeed", 85, "Expired", "Yes", "Active"],
        ["Green", "Applied Award", "Fellowship", "2027-02-01", "Fully Funded", "Astrophysics", "https://uni.edu/applied", "Submitted", "CERN", "2026-11-10", "OpportunityGenie", 92, "Applied", "Yes", "Applied"],
        ["Red", "Low Fit Award", "MSc", "2027-04-01", "Self Funded", "Accounting", "https://uni.edu/red", "Not eligible", "Biz", "2026-11-20", "PortalFeed", 25, "Low fit", "Yes", "Active"],
        ["Yellow", "Deleted Award", "MSc", "Rolling", "Partial", "STEM", "https://uni.edu/deleted", "DELETE", "Uni X", "2026-11-20", "PortalFeed", 60, "Manual delete", "Yes", "Active"],
    ]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(cols)
    for r in rows:
        ws.append(r)
    wb.save(excel_path)
    wb.close()

    stats = clean_excel.clean_tracker(
        excel_path=str(excel_path),
        remove_stale=True,
        archive_done=True,
        remove_red=True,
        today=REF_DATE,
    )
    assert stats["initial"] == 6
    assert stats["kept"] == 1
    assert stats["removed_stale"] == 1
    assert stats["archived_done"] == 1
    assert stats["removed_red"] == 1
    assert stats["removed_deleted"] == 1
    assert stats["deduped"] == 1

    active_df = pd.read_excel(excel_path, sheet_name=0, keep_default_na=False)
    assert list(active_df["Title"]) == ["Keep Physics MSc"]
    arch_df = pd.read_excel(excel_path, sheet_name="Archive_Done_Applied", keep_default_na=False)
    assert list(arch_df["Title"]) == ["Applied Award"]

    for suppressed_url in (
        "https://uni.edu/expired",
        "https://uni.edu/applied",
        "https://uni.edu/red",
        "https://uni.edu/deleted",
    ):
        assert queue_store.is_processed_or_suppressed([suppressed_url], db_path=str(db_path)) is True

    queue_store.mark_processed(["https://orphan.example.org/never-exported"], db_path=str(db_path))
    queue_store.append_to_backlog(
        [
            {"link": "https://uni.edu/expired", "text": "Already expired suppressed item"},
            {"link": "https://uni.edu/brand-new", "text": "Brand new unseen scholarship item"},
        ],
        backlog_path=str(backlog_path),
    )

    rec_stats = reconcile_db.reconcile(
        excel_path=str(excel_path),
        db_path=str(db_path),
        backlog_path=str(backlog_path),
    )
    assert rec_stats["suppressed"] >= 4
    assert queue_store.is_processed_or_suppressed(["https://uni.edu/expired"], db_path=str(db_path)) is True
    assert queue_store.is_processed_or_suppressed(["https://uni.edu/deleted"], db_path=str(db_path)) is True
    assert queue_store.is_processed_or_suppressed(["https://uni.edu/applied"], db_path=str(db_path)) is True
    assert queue_store.is_processed_or_suppressed(["https://uni.edu/keep"], db_path=str(db_path)) is True
    assert queue_store.is_processed_or_suppressed(["https://orphan.example.org/never-exported"], db_path=str(db_path)) is False

    remaining_backlog = queue_store.load_backlog(str(backlog_path))
    assert [m["link"] for m in remaining_backlog] == ["https://uni.edu/brand-new"]

    mark_res = clean_excel.mark_row_status(2, "Done", excel_path=str(excel_path), archive_done=True)
    assert mark_res["status"] == "Done"
    assert mark_res["archived"] is True
    assert queue_store.is_processed_or_suppressed(["https://uni.edu/keep"], db_path=str(db_path)) is True
    arch_after = pd.read_excel(excel_path, sheet_name="Archive_Done_Applied", keep_default_na=False)
    assert set(arch_after["Title"]) == {"Applied Award", "Keep Physics MSc"}
