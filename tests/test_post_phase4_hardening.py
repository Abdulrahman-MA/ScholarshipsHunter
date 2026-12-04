"""Regression tests for Post-Phase 4 QA & Full EGM Audit hardening (Batches 1-3).

Covers P0-P2 fixes across store, queue, SSRF, desktop runner/server, upstream feeds,
review/applier/profiles, embeddings/gold, and unified telemetry — 100% offline.
"""

from __future__ import annotations

import datetime as dt
import http.server
import json
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src import telemetry  # noqa: E402
from src.ai import embed, gold  # noqa: E402
from src.assist import applier, cli as assist_cli, profiles, review  # noqa: E402
from src.core import http_client, queue_store  # noqa: E402
from src.desktop import runner, server  # noqa: E402
from src.sources import backfill, registry  # noqa: E402
from src.store import migrate, queue as store_queue, writer  # noqa: E402


# ---------------------------------------------------------------------------
# P0-1: Linux CI "oem" codec crash in src/desktop/runner.py
# ---------------------------------------------------------------------------


def test_p0_1_runner_decode_console_bytes_safe_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner.sys, "platform", "linux")
    assert runner._decode_console_bytes(b"ERROR: Access is denied.") == "ERROR: Access is denied."


# ---------------------------------------------------------------------------
# P0-2: Red-row single-hash suppression + preserved statuses
# ---------------------------------------------------------------------------


def test_p0_2_remove_red_opportunities_suppresses_and_preserves_done(tmp_path: Path) -> None:
    db_path = str(tmp_path / "red.db")
    migrate.apply_migrations(db_path)

    red_url = "https://example.org/low-fit-accounting"
    done_red_url = "https://example.org/saved-red-item"
    writer.upsert_opportunities(
        [
            {
                "Title": "Accounting Scholarship",
                "Link": red_url,
                "Match Score": 20,
                "Category": "Red",
                "Web Source": "TestPortal",
                "Status": "Active",
            },
            {
                "Title": "Saved Low Fit Item",
                "Link": done_red_url,
                "Match Score": 30,
                "Category": "Red",
                "Web Source": "TestPortal",
                "Status": "Waiting",
            },
        ],
        db_path=db_path,
    )

    removed = writer.remove_red_opportunities(db_path=db_path)
    assert removed == 1
    assert queue_store.is_processed_or_suppressed([red_url], db_path=db_path) is True
    assert queue_store.is_processed_or_suppressed([done_red_url], db_path=db_path) is False


# ---------------------------------------------------------------------------
# P0-3: Desktop runner report_path confinement & fail-closed Arg.kind
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.md",
        "data/reports/../../evil.md",
        "C:/Windows/win.ini",
        "/etc/passwd",
        "data/reports/not_markdown.txt",
        "-flag.md",
        "data/reports",
    ],
)
def test_p0_3_runner_report_path_blocks_traversal(bad_path: str) -> None:
    task = runner.TASKS["source_provenance"]
    with pytest.raises(ValueError):
        runner.validate_args(task, {"output": bad_path})


def test_p0_3_runner_report_path_accepts_safe_path_and_rejects_unknown_kind() -> None:
    task = runner.TASKS["source_provenance"]
    ok = runner.validate_args(task, {"output": "data/reports/my_audit.md"})
    assert ok["output"] == "data/reports/my_audit.md"

    bad_task = runner.Task(
        "bad",
        "Bad",
        "Test",
        lambda a: [],
        (runner.Arg("x", "X", "val", "unsupported_kind"),),
    )
    with pytest.raises(ValueError, match="Unsupported argument kind"):
        runner.validate_args(bad_task, {"x": "val"})


# ---------------------------------------------------------------------------
# P0-4: SSRF DNS resolution & per-hop redirect validation
# ---------------------------------------------------------------------------


def test_p0_4_ssrf_blocks_dns_resolving_to_private_or_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(2, 1, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(http_client.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError):
        http_client.validate_public_http_url("https://rebind.example.test/secret", allow_loopback=False)


def test_p0_4_fetch_url_blocks_loopback_by_default_and_allows_explicit() -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/probe"
        with pytest.raises(ValueError):
            http_client.fetch_url(url, timeout=5.0)
        _, body, status = http_client.fetch_url(url, timeout=5.0, allow_loopback=True)
        assert status == 200
        assert body == "ok"
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# P0-5 & P0-6: Queue worker fencing, poison-pill dead-letter, non-canonical ack,
# >200 & merged JSON+SQLite load_backlog, fast read-only migration check
# ---------------------------------------------------------------------------


def test_p0_5_queue_fencing_and_poison_pill_dead_letter(tmp_path: Path) -> None:
    db_path = str(tmp_path / "queue.db")
    migrate.apply_migrations(db_path)

    store_queue.enqueue_items(
        [{"link": "https://example.org/p1", "title": "P1", "text": "body text " * 15}],
        db_path=db_path,
    )
    batch1 = store_queue.claim_batch("worker-a", limit=5, lease_seconds=0, max_attempts=2, db_path=db_path)
    assert len(batch1) == 1
    h = batch1[0]["item_hash"]

    # Expire lease and claim with worker-b (attempts becomes 2)
    batch2 = store_queue.claim_batch("worker-b", limit=5, lease_seconds=0, max_attempts=2, db_path=db_path)
    assert len(batch2) == 1
    assert batch2[0]["attempts"] == 2

    # Stale worker-a cannot fail or ack worker-b's lease
    assert store_queue.fail_item(h, error="stale", worker_id="worker-a", db_path=db_path) == "stale_lease"
    assert store_queue.ack_items([h], worker_id="worker-a", db_path=db_path) == 0

    # Once expired with attempts >= max_attempts (2), next claim dead-letters poison pill
    batch3 = store_queue.claim_batch("worker-c", limit=5, lease_seconds=60, max_attempts=2, db_path=db_path)
    assert batch3 == []
    stats = store_queue.queue_stats(db_path=db_path)
    assert stats["dead"] == 1
    assert stats.get("pending", 0) == 0


def test_p0_5_queue_store_merges_json_and_sqlite_and_acks_non_canonical(tmp_path: Path) -> None:
    db_path = str(tmp_path / "q.db")
    backlog_path = str(tmp_path / "backlog.json")
    migrate.apply_migrations(db_path)

    # 1 item in JSON backlog + 205 items in SQLite ingest_queue
    queue_store.save_backlog(
        [{"link": "https://example.org/json-only", "text": "JSON item " * 15}],
        backlog_path=backlog_path,
    )
    db_items = [
        {"link": f"https://example.org/db-{i}?utm_source=feed", "text": f"DB item {i} " * 15}
        for i in range(205)
    ]
    store_queue.enqueue_items(db_items, db_path=db_path)

    merged = queue_store.load_backlog(backlog_path=backlog_path, db_path=db_path)
    assert len(merged) == 206

    # Non-canonical URL with tracking param still acks cleanly in SQLite ingest_queue
    queue_store.remove_from_backlog(
        ["https://example.org/db-0?utm_source=feed"],
        backlog_path=backlog_path,
        db_path=db_path,
    )
    stats = store_queue.queue_stats(db_path=db_path)
    assert stats["done"] >= 1


def test_p0_6_apply_migrations_fast_path_under_active_writer_lock(tmp_path: Path) -> None:
    db_path = str(tmp_path / "wal.db")
    migrate.apply_migrations(db_path)

    locker = sqlite3.connect(db_path, timeout=5.0)
    try:
        locker.execute("BEGIN IMMEDIATE")
        # Must NOT block on BEGIN IMMEDIATE since DB is already at LATEST_VERSION
        applied = migrate.apply_migrations(db_path)
        assert applied == []
    finally:
        locker.rollback()
        locker.close()


# ---------------------------------------------------------------------------
# P1: Registry direct-source guard, backfill dry-run & euraxess filtering
# ---------------------------------------------------------------------------


def test_p1_registry_pruning_never_disables_direct_sources() -> None:
    portals = {
        "inspirehep": {
            "key": "inspirehep",
            "name": "INSPIRE-HEP Jobs",
            "origin_type": "direct_funding_agency",
            "enabled": True,
        },
        "noisy_blog": {
            "key": "noisy_blog",
            "name": "Noisy Blog",
            "origin_type": "aggregator_portal",
            "enabled": True,
        },
    }
    rows = [
        {"source_key": "inspirehep", "total_items": 20, "overlap_rate": 0.95, "unique_qualified_yield": 0},
        {"source_key": "noisy_blog", "total_items": 20, "overlap_rate": 0.95, "unique_qualified_yield": 0},
    ]
    res = registry.apply_pruning_policy(portals, rows, apply=False)
    assert res["candidates"] == ["noisy_blog"]
    assert "inspirehep" not in res["candidates"]
    assert portals["inspirehep"]["enabled"] is True


def test_p1_backfill_euraxess_excludes_search_and_dry_run_creates_no_db(tmp_path: Path) -> None:
    html = """
    <html><body>
      <nav><a href="/jobs/search?sort[name]=created">Oldest offers first</a></nav>
      <main>
        <a href="/jobs/search">Find Jobs</a>
        <a href="/jobs/394812">PhD Position in Theoretical High-Energy Physics</a>
      </main>
    </body></html>
    """
    cfg = registry.DEFAULT_PORTALS["euraxess"]
    parsed = backfill.parse_direct_html_index(html, "https://euraxess.ec.europa.eu/jobs/search", cfg=cfg)
    assert len(parsed) == 1
    assert parsed[0]["link"].endswith("/jobs/394812")
    assert "Oldest offers first" not in parsed[0]["raw_text"]

    missing_db = tmp_path / "never_created.db"
    res = backfill.run_backfill(
        source_keys=["euraxess"],
        db_path=str(missing_db),
        limit=5,
        dry_run=True,
        fetch_fn=lambda url: (url, html, 200),
    )
    assert res["fetched_total"] == 1
    assert not missing_db.exists()


# ---------------------------------------------------------------------------
# P1/P2: Review regexes, assist ics columns/filters, applier citizenship & fees
# ---------------------------------------------------------------------------


def test_p1_review_flags_ielts_band_airfare_and_handles_currencies() -> None:
    opp = (
        "Partial tuition waiver only. Fixed deadline 2027-01-15. "
        "IELTS 7.0 is required for all non-native applicants. Stipend: EUR 1,000 per month."
    )
    doc = (
        "This fellowship covers full airfare to Europe. "
        "I am applying under the rolling deadline. "
        "My IELTS is waived for this program. "
        "The $1,100 monthly stipend supports living costs."
    )
    report = review.review_document(doc, opportunity_text=opp, rubric="sop_review")
    cats = {f.category for f in report.unsupported_claims}
    assert "funding_contradiction" in cats
    assert "deadline_contradiction" in cats
    assert "test_waiver_contradiction" in cats
    # $1,100 vs EUR 1,000 (~$1,080) should NOT false-positive as a stipend contradiction
    assert "duration_stipend_contradiction" not in cats

    # Extreme cross-currency exaggeration ($5,000 vs EUR 1,000) MUST still flag
    doc_big = "The $5,000 monthly stipend supports living costs."
    report_big = review.review_document(doc_big, opportunity_text=opp, rubric="sop_review")
    assert any(f.category == "duration_stipend_contradiction" for f in report_big.unsupported_claims)


def test_p1_assist_ics_filters_columns_excludes_expired_and_done_and_omits_inline_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = str(tmp_path / "ics.db")
    migrate.apply_migrations(db_path)
    future_date = (dt.date.today() + dt.timedelta(days=45)).isoformat()
    past_date = (dt.date.today() - dt.timedelta(days=10)).isoformat()

    writer.upsert_opportunities(
        [
            {
                "Title": "Open CERN Physics Fellowship",
                "Institution/Country": "CERN, Switzerland",
                "Link": "https://careers.cern/jobs/1",
                "Deadline": future_date,
                "Web Source": "CERN Careers",
                "Status": "Active",
                "Match Score": 92,
            },
            {
                "Title": "Done CERN Fellowship",
                "Institution/Country": "CERN, Switzerland",
                "Link": "https://careers.cern/jobs/2",
                "Deadline": future_date,
                "Web Source": "CERN Careers",
                "Status": "Done",
                "Match Score": 90,
            },
            {
                "Title": "Expired CERN Fellowship",
                "Institution/Country": "CERN, Switzerland",
                "Link": "https://careers.cern/jobs/3",
                "Deadline": past_date,
                "Web Source": "CERN Careers",
                "Status": "Active",
                "Match Score": 88,
            },
        ],
        db_path=db_path,
    )

    out_ics = tmp_path / "out.ics"
    rc = assist_cli.main(
        ["ics", "--db", db_path, "--key", "Switzerland", "--output", str(out_ics), "--json"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["result"]["events_written"] == 1
    assert "ics_text" not in payload["result"]
    assert payload["result"]["ics_bytes"] > 0
    assert out_ics.exists()


def test_p2_applier_citizenship_fee_thousands_and_ics_url_sanitization() -> None:
    non_eu_profile = profiles.ApplicantProfileData(
        id="egy_non_eu",
        name="Test Applicant",
        degree_held="B.Sc.",
        field="Physics",
        citizenship="Egyptian (Non-EU)",
    )
    austrian_profile = profiles.ApplicantProfileData(
        id="austria_test",
        name="Austrian Applicant",
        degree_held="B.Sc.",
        field="Physics",
        citizenship="Austria",
    )

    eu_opp = {
        "canonical_key": "https://example.org/eu-only",
        "title": "EU Citizens Only Physics Grant",
        "institution": "EU University",
        "link": "https://example.org/eu-only",
        "deadline": "2027-05-01",
        "funding": "Full",
        "fields": "Physics",
        "ai_rationale": "Open to EU citizens only.",
    }
    us_opp = {
        "canonical_key": "https://example.org/us-only",
        "title": "US Citizens Only Fellowship",
        "institution": "US University",
        "link": "https://example.org/us-only",
        "deadline": "2027-05-01",
        "funding": "Full",
        "fields": "Physics",
        "ai_rationale": "Restricted to US citizens only.",
    }

    chk_eu = applier.build_application_checklist(eu_opp, non_eu_profile)
    assert any(g.code == "CITIZENSHIP_EU_ONLY" for g in chk_eu.gaps)

    chk_us = applier.build_application_checklist(us_opp, austrian_profile)
    assert any(g.code == "CITIZENSHIP_DOMESTIC_ONLY" for g in chk_us.gaps)

    assert applier._parse_fee_usd("$1,000") == 1000.0

    ics_res = applier.export_ics_calendar(
        [
            {
                "canonical_key": "https://example.org/safe",
                "title": "Safe Event",
                "institution": "Inst",
                "funding": "Full",
                "deadline": "2027-06-15",
                "link": "https://example.org/apply\r\nSUMMARY:INJECTED",
            }
        ]
    )
    assert "\r\nSUMMARY:INJECTED" not in ics_res["ics_text"]
    assert "\nSUMMARY:INJECTED" not in ics_res["ics_text"]
    assert "URL:https://example.org/apply\r\n" in ics_res["ics_text"]


def test_p1_profiles_blocks_substring_credential_keys_and_key_prefixes() -> None:
    with pytest.raises(ValueError):
        profiles.ApplicantProfileData(
            id="bad_key",
            name="Test",
            degree_held="B.Sc.",
            field="Physics",
            constraints={"groq_api_key": "placeholder"},
        )
    with pytest.raises(ValueError):
        profiles.ApplicantProfileData(
            id="bad_val",
            name="Test",
            degree_held="B.Sc.",
            field="Physics",
            summary="My secret is gsk_1234567890abcdef1234567890",
        )


# ---------------------------------------------------------------------------
# P1: Embedder header auth, gold fail-closed & no rationale leakage, telemetry
# ---------------------------------------------------------------------------


def test_p1_gemini_embedder_uses_header_not_query_param() -> None:
    captured_req = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"embedding": {"values": [1.0, 0.0, 0.0]}}).encode("utf-8")

    def fake_urlopen(req, timeout=30.0):
        captured_req["url"] = req.full_url
        captured_req["headers"] = {k.lower(): v for k, v in req.header_items()}
        return FakeResp()

    emb = embed.GeminiEmbedder(api_key="test-secret-key-999")
    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        vec = emb.embed_text("physics fellowship")

    assert len(vec) == 3
    assert "test-secret-key-999" not in captured_req["url"]
    assert "?key=" not in captured_req["url"]
    assert captured_req["headers"].get("x-goog-api-key") == "test-secret-key-999"


def test_p1_gold_manifest_fail_closed_and_no_rationale_leakage(tmp_path: Path) -> None:
    gold_file = tmp_path / "unmanifested.jsonl"
    gold_file.write_text("", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        gold.load_gold_set(gold_file, verify_hash=True)

    db_path = str(tmp_path / "gold.db")
    migrate.apply_migrations(db_path)
    writer.upsert_opportunities(
        [
            {
                "Title": "Journalism Fellowship",
                "Institution/Country": "Media Institute",
                "Link": "https://example.org/journalism",
                "Fields": "Journalism, Media Studies",
                "Funding": "Partial",
                "Match Score": 10,
                "Category": "Red",
                "AI Rationale": "Score set to 0 because it does not align with physics research interests.",
                "Web Source": "TestPortal",
            }
        ],
        db_path=db_path,
    )
    items = gold.build_gold_v1_from_db(db_path=db_path, target_size=5)
    assert len(items) == 1
    assert "Score set to 0" not in items[0].text
    assert items[0].decision_labels.field_fit == "unrelated"


def test_p1_main_and_run_all_share_canonical_src_telemetry_module() -> None:
    import run_all
    import src.main as src_main

    assert src_main.telemetry is telemetry
    assert run_all.telemetry is telemetry


def test_p1_desktop_server_security_headers_and_hash_scrub() -> None:
    httpd, url = server.make_server(port=0, api=SimpleNamespace())
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        base = url.split("#", 1)[0]
        import urllib.request

        with urllib.request.urlopen(base, timeout=5.0) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            assert headers.get("x-frame-options") == "DENY"
            assert headers.get("referrer-policy") == "no-referrer"
            assert "default-src 'self'" in (headers.get("content-security-policy") or "")
    finally:
        httpd.shutdown()
        httpd.server_close()

    bridge_js = (REPO_ROOT / "src" / "desktop" / "ui" / "http-bridge.js").read_text(encoding="utf-8")
    assert "replaceState" in bridge_js


def test_p3_store_submodules_emit_zero_runpy_warnings() -> None:
    for mod in ("src.store.export_excel", "src.store.import_excel"):
        proc = subprocess.run(
            [sys.executable, "-W", "error::RuntimeWarning", "-m", mod, "--help"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"{mod} stderr: {proc.stderr}"
