"""Comprehensive offline test suite for Epic A platform modules (A1-A5, E1).

All tests are 100% offline and isolated via tmp_path / monkeypatch so live
data/processed_history.db and scholarships_tracker.xlsx are never read or mutated.
"""
from __future__ import annotations

import datetime as dt
import json
import multiprocessing
from pathlib import Path
import re
import sqlite3
import sys
import traceback
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src.analytics import build_marts, cli as analytics_cli, duck
from src.core import config as src_config
from src.core import exporter, http_client, matcher
from src.store import export_excel, identity, import_excel, migrate, queue, writer
from src.utils import clean_excel, deep_evaluator, reconcile_db


def _patch_all_configs(monkeypatch: pytest.MonkeyPatch, **attrs: Any) -> None:
    """Patch config attributes on both src.core.config and core.config if loaded."""
    targets = [src_config]
    core_cfg = sys.modules.get("core.config")
    if core_cfg is not None and core_cfg is not src_config:
        targets.append(core_cfg)
    for cfg in targets:
        for key, val in attrs.items():
            monkeypatch.setattr(cfg, key, val, raising=False)


def _make_extraction(
    title: str,
    link: str,
    score: int = 88,
    deadline: str = "2099-12-31",
    institution: str = "CERN, Switzerland",
    funding: str = "Fully Funded",
    opp_type: str = "Fellowship",
    fields: list[str] | None = None,
    reasoning: str = "Strong theoretical physics alignment.",
    action_items: str = "Prepare CV and research statement.",
) -> matcher.OpportunityExtraction:
    return matcher.OpportunityExtraction(
        match_score=score,
        category="Green" if score >= 75 else ("Yellow" if score >= 50 else "Red"),
        opportunity_title=title,
        opportunity_type=opp_type,
        institution_or_country=institution,
        deadline=deadline,
        funding_status=funding,
        fields_of_study=fields or ["Theoretical Physics", "HEP"],
        application_link=link,
        reasoning=reasoning,
        action_items=action_items,
    )


def _mp_queue_worker(
    worker_id: str,
    db_path: str,
    result_queue: Any,
) -> None:
    """Module-level worker for Windows spawn-safe multiprocessing queue test."""
    claimed_hashes: list[str] = []
    try:
        while True:
            batch = queue.claim_batch(
                worker_id=worker_id,
                limit=10,
                lease_seconds=30,
                db_path=db_path,
            )
            if not batch:
                break
            hashes = [str(item["item_hash"]) for item in batch]
            hb_count = queue.heartbeat_lease(
                hashes,
                worker_id=worker_id,
                lease_seconds=60,
                db_path=db_path,
            )
            if hb_count != len(hashes):
                raise AssertionError(
                    f"{worker_id}: heartbeat updated {hb_count} != {len(hashes)}"
                )
            ack_count = queue.ack_items(
                hashes,
                status="done",
                reason="worker_completed",
                db_path=db_path,
            )
            if ack_count != len(hashes):
                raise AssertionError(
                    f"{worker_id}: ack updated {ack_count} != {len(hashes)}"
                )
            claimed_hashes.extend(hashes)
        result_queue.put({"worker_id": worker_id, "hashes": claimed_hashes, "error": None})
    except BaseException:
        result_queue.put(
            {"worker_id": worker_id, "hashes": claimed_hashes, "error": traceback.format_exc()}
        )


# ---------------------------------------------------------------------------
# A1: migrate.py, schema.sql, writer.py
# ---------------------------------------------------------------------------


def test_a1_fresh_db_migrations_create_all_tables_and_are_idempotent(tmp_path: Path) -> None:
    db_path = str(tmp_path / "fresh.db")

    assert migrate.current_version(db_path) == 0

    applied_first = migrate.apply_migrations(db_path)
    assert applied_first == [1, 2]
    assert migrate.current_version(db_path) >= 2

    # Re-running apply_migrations is idempotent.
    assert migrate.apply_migrations(db_path) == []
    assert migrate.current_version(db_path) >= 2

    conn = sqlite3.connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        expected_tables = {
            "schema_migrations",
            "opportunities",
            "evaluations",
            "ingest_queue",
            "processed_hashes",
            "suppressed_hashes",
            "sources",
            "source_observations",
            "raw_documents",
            "profiles",
            "applications",
        }
        assert expected_tables.issubset(tables)
    finally:
        conn.close()


def test_a1_legacy_db_upgrade_preserves_rows_and_backfills_columns(tmp_path: Path) -> None:
    db_path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE opportunities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                opp_type TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT 'Unspecified',
                funding TEXT NOT NULL DEFAULT '',
                fields TEXT NOT NULL DEFAULT '',
                link TEXT NOT NULL DEFAULT '',
                action_items TEXT NOT NULL DEFAULT '',
                institution TEXT NOT NULL DEFAULT '',
                scraped_date TEXT NOT NULL DEFAULT '',
                web_source TEXT NOT NULL DEFAULT '',
                match_score INTEGER,
                ai_rationale TEXT NOT NULL DEFAULT '',
                deep_checked TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Active',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT NOT NULL,
                evaluator TEXT NOT NULL,
                match_score INTEGER,
                category TEXT NOT NULL DEFAULT '',
                deadline TEXT NOT NULL DEFAULT '',
                funding TEXT NOT NULL DEFAULT '',
                ai_rationale TEXT NOT NULL DEFAULT '',
                action_items TEXT NOT NULL DEFAULT '',
                evaluated_at TEXT NOT NULL
            );

            CREATE TABLE ingest_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_key TEXT UNIQUE NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                leased_by TEXT,
                leased_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE processed_hashes (
                hash TEXT PRIMARY KEY
            );

            CREATE TABLE suppressed_hashes (
                hash TEXT PRIMARY KEY
            );

            CREATE TABLE sources (
                key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT INTO opportunities (
                canonical_key, category, title, link, match_score, status, archived,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.org/legacy-fellowship",
                "Green",
                "Legacy Fellowship",
                "https://example.org/legacy-fellowship?utm_source=feed",
                89,
                "Active",
                0,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO ingest_queue (
                canonical_key, link, title, source, payload_json, status,
                attempts, leased_by, leased_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.org/queued-item",
                "https://example.org/queued-item?fbclid=abc",
                "Queued Legacy Program",
                "profellow",
                '{"title": "Queued Legacy Program"}',
                "leased",
                1,
                "legacy-worker",
                "2026-01-02T00:00:00Z",
                "2026-01-01T12:00:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    applied = migrate.apply_migrations(db_path)
    assert applied == [1, 2]
    assert migrate.current_version(db_path) >= 2
    assert migrate.apply_migrations(db_path) == []

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        opp_cols = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)").fetchall()}
        assert {"canonical_url", "raw_hash", "notes"}.issubset(opp_cols)

        eval_cols = {r[1] for r in conn.execute("PRAGMA table_info(evaluations)").fetchall()}
        assert {"raw_hash", "raw_json", "model_name"}.issubset(eval_cols)

        opp_row = conn.execute(
            "SELECT title, canonical_url, raw_hash, notes FROM opportunities WHERE canonical_key = ?",
            ("https://example.org/legacy-fellowship",),
        ).fetchone()
        assert opp_row is not None
        assert opp_row["title"] == "Legacy Fellowship"
        assert opp_row["canonical_url"] == "https://example.org/legacy-fellowship"

        q_row = conn.execute(
            "SELECT url, canonical_url, item_hash, lease_owner, updated_at FROM ingest_queue"
        ).fetchone()
        assert q_row is not None
        assert q_row["url"] == "https://example.org/queued-item?fbclid=abc"
        assert q_row["canonical_url"] == "https://example.org/queued-item"
        assert q_row["item_hash"] == identity.get_hash("https://example.org/queued-item?fbclid=abc")
        assert q_row["lease_owner"] == "legacy-worker"
        assert q_row["updated_at"] == "2026-01-01T12:00:00Z"

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {"raw_documents", "profiles", "applications", "source_observations"}.issubset(tables)
    finally:
        conn.close()


def test_a1_writer_auxiliary_roundtrips(tmp_path: Path) -> None:
    db_path = str(tmp_path / "aux.db")
    migrate.apply_migrations(db_path)

    doc_id = writer.record_raw_document(
        canonical_key="https://example.org/doc-1",
        source_key="profellow",
        url="https://example.org/doc-1",
        raw_text="Full scholarship announcement text.",
        fetched_at="2026-12-01T08:00:00Z",
        db_path=db_path,
    )
    assert isinstance(doc_id, int) and doc_id > 0

    writer.upsert_profile(
        profile_id="applicant-main",
        name="Applicant A",
        profile_text="BSc Physics, applying for MSc Theoretical Physics",
        constraints_json={"funding": "Full", "regions": ["EU", "JP"]},
        db_path=db_path,
    )
    writer.upsert_profile(
        profile_id="applicant-main",
        name="Applicant A Updated",
        profile_text="BSc Physics + Research Internship",
        constraints_json={"funding": "Full", "regions": ["EU"]},
        db_path=db_path,
    )

    writer.upsert_application(
        canonical_key="https://example.org/doc-1",
        status="applied",
        applied_at="2026-12-01T09:00:00Z",
        notes="Uploaded transcripts",
        db_path=db_path,
    )
    writer.upsert_application(
        canonical_key="https://example.org/doc-1",
        status="submitted",
        applied_at="",
        notes="Portal confirmation received",
        db_path=db_path,
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        raw_row = conn.execute(
            "SELECT * FROM raw_documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        assert raw_row is not None
        assert raw_row["canonical_key"] == "https://example.org/doc-1"
        assert raw_row["source_key"] == "profellow"
        assert raw_row["raw_text"] == "Full scholarship announcement text."
        assert len(raw_row["content_hash"]) == 64

        prof_rows = conn.execute("SELECT * FROM profiles").fetchall()
        assert len(prof_rows) == 1
        assert prof_rows[0]["name"] == "Applicant A Updated"
        assert "Research Internship" in prof_rows[0]["profile_text"]
        assert json.loads(prof_rows[0]["constraints_json"]) == {
            "funding": "Full",
            "regions": ["EU"],
        }

        app_rows = conn.execute("SELECT * FROM applications").fetchall()
        assert len(app_rows) == 1
        assert app_rows[0]["canonical_key"] == "https://example.org/doc-1"
        assert app_rows[0]["status"] == "Submitted"
        assert app_rows[0]["applied_at"] == "2026-12-01T09:00:00Z"
        assert app_rows[0]["notes"] == "Portal confirmation received"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# A2: import_excel.py
# ---------------------------------------------------------------------------


def _build_multi_sheet_tracker(xlsx_path: Path) -> None:
    active_df = pd.DataFrame(
        [
            {
                "Category": "Green",
                "Title": "CERN Summer Student",
                "Type": "Internship",
                "Deadline": "2027-01-31",
                "Funding": "Fully Funded",
                "Fields": "Theoretical Physics",
                "Link": "https://home.cern/summer?utm_source=portal",
                "Action Items": "Submit CV",
                "Institution/Country": "CERN, Switzerland",
                "Scraped Date": "2026-11-25",
                "Web Source": "Portal",
                "Match Score": 92,
                "AI Rationale": "Excellent physics fit",
                "Deep Checked": "Yes",
                "Status": "Active",
            },
            {
                "Category": "Yellow",
                "Title": "ICTP Diploma",
                "Type": "MSc",
                "Deadline": "2027-02-15",
                "Funding": "Fully Funded",
                "Fields": "High Energy Physics",
                "Link": "https://www.ictp.it/diploma",
                "Action Items": "Two reference letters",
                "Institution/Country": "ICTP, Italy",
                "Scraped Date": "2026-11-26",
                "Web Source": "Seed",
                "Match Score": 72,
                "AI Rationale": "Solid HEP program",
                "Deep Checked": "",
                "Status": "Active",
            },
        ]
    )
    archive_df = pd.DataFrame(
        [
            {
                "Category": "Green",
                "Title": "OIST Internship",
                "Type": "Internship",
                "Deadline": "2027-03-01",
                "Funding": "Fully Funded",
                "Fields": "Physics",
                "Link": "https://admissions.oist.jp/apply",
                "Action Items": "Completed form",
                "Institution/Country": "OIST, Japan",
                "Scraped Date": "2026-11-20",
                "Web Source": "Seed",
                "Match Score": 85,
                "AI Rationale": "Great research group",
                "Deep Checked": "Yes",
                "Status": "",  # Blank status in Archive_Done_Applied should default to 'Done'
            }
        ]
    )
    meta_df = pd.DataFrame([{"Metric": "Total", "Value": 3}])

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as xw:
        active_df.to_excel(xw, sheet_name="Active_Scholarships", index=False)
        archive_df.to_excel(xw, sheet_name="Archive_Done_Applied", index=False)
        meta_df.to_excel(xw, sheet_name="Summary_Meta", index=False)


def test_a2_import_excel_dry_run_idempotency_and_csv(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "tracker.xlsx"
    _build_multi_sheet_tracker(xlsx_path)

    db_path = str(tmp_path / "imported.db")
    migrate.apply_migrations(db_path)

    # Dry run performs zero writes.
    dry_stats = import_excel.import_workbook(str(xlsx_path), db_path=db_path, dry_run=True)
    assert dry_stats["dry_run"] is True
    assert dry_stats["rows_read"] == 3
    assert dry_stats["inserted"] == 3
    assert dry_stats["sheets_read"] == ["Active_Scholarships", "Archive_Done_Applied"]

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0
    finally:
        conn.close()

    # First real import.
    first = import_excel.import_workbook(str(xlsx_path), db_path=db_path, dry_run=False)
    assert first["dry_run"] is False
    assert first["rows_read"] == 3
    assert first["inserted"] == 3
    assert first["updated"] == 0
    assert first["evaluations_created"] == 3

    # Second import is 100% idempotent.
    second = import_excel.import_workbook(str(xlsx_path), db_path=db_path, dry_run=False)
    assert second["inserted"] == 0
    assert second["updated"] == 0
    assert second["skipped_existing"] == 3
    assert second["evaluations_created"] == 0
    assert second["hashes_seeded"] == 0

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        opps = conn.execute("SELECT * FROM opportunities ORDER BY id ASC").fetchall()
        assert len(opps) == 3

        archived_rows = [dict(r) for r in opps if r["canonical_key"] == "https://admissions.oist.jp/apply"]
        assert len(archived_rows) == 1
        assert archived_rows[0]["archived"] == 1
        assert archived_rows[0]["status"] == "Done"

        eval_counts = conn.execute(
            """
            SELECT canonical_key, COUNT(*) AS cnt
            FROM evaluations
            WHERE evaluator = 'legacy_import' OR model_name = 'legacy_import'
            GROUP BY canonical_key
            """
        ).fetchall()
        assert len(eval_counts) == 3
        assert all(row["cnt"] == 1 for row in eval_counts)
    finally:
        conn.close()

    # CSV import into a separate temp DB.
    csv_path = tmp_path / "legacy_export.csv"
    pd.DataFrame(
        [
            {
                "Program Name": "Perimeter Scholars International",
                "Application Link": "https://perimeterinstitute.ca/psi",
                "Institution": "Perimeter Institute",
                "Country": "Canada",
                "Match Score": 94,
                "Deadline": "2027-02-01",
                "Web Source": "Portal",
            }
        ]
    ).to_csv(csv_path, index=False)

    csv_db = str(tmp_path / "csv_import.db")
    csv_stats = import_excel.import_workbook(str(csv_path), db_path=csv_db)
    assert csv_stats["sheets_read"] == ["CSV"]
    assert csv_stats["inserted"] == 1

    conn = sqlite3.connect(csv_db)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT title, institution, category FROM opportunities").fetchone()
        assert row is not None
        assert row["title"] == "Perimeter Scholars International"
        assert row["institution"] == "Perimeter Institute, Canada"
        assert row["category"] == "Green"
    finally:
        conn.close()


def test_a2_import_excel_cli_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    xlsx_path = tmp_path / "cli_tracker.xlsx"
    _build_multi_sheet_tracker(xlsx_path)
    db_path = str(tmp_path / "cli.db")

    exit_code = import_excel.main(
        ["--input", str(xlsx_path), "--db", db_path, "--json"]
    )
    assert exit_code == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["rows_read"] == 3
    assert payload["inserted"] == 3
    assert payload["evaluations_created"] == 3
    assert payload["dry_run"] is False


# ---------------------------------------------------------------------------
# A3: Pure Excel Projection & Write Boundary
# ---------------------------------------------------------------------------


def test_a3_exporter_clean_tracker_deep_evaluator_and_pure_projection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = str(tmp_path / "data" / "processed_history.db")
    xlsx_path = tmp_path / "scholarships_tracker.xlsx"
    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(tmp_path / "data"),
        DB_FILE=db_path,
        PROCESSED_SQLITE_DB=db_path,
        EXCEL_FILE=str(xlsx_path),
        OUTPUT_EXCEL_FILE=str(xlsx_path),
    )

    opps = [
        {
            "opp": _make_extraction(
                title="CERN Theoretical Fellowship",
                link="https://careers.cern/theory",
                score=91,
                deadline="2099-12-31",
            ),
            "msg": {"source": "ProFellow", "scraped_date": "2026-11-30", "status": "Active"},
        },
        {
            "opp": _make_extraction(
                title="Expired Grant",
                link="https://example.org/expired-grant",
                score=82,
                deadline="2020-01-01",
            ),
            "msg": {"source": "Portal", "scraped_date": "2026-11-30", "status": "Active"},
        },
        {
            "opp": _make_extraction(
                title="Low Fit Biology Grant",
                link="https://example.org/red-bio",
                score=25,
                deadline="2099-11-30",
            ),
            "msg": {"source": "Portal", "scraped_date": "2026-11-30", "status": "Active"},
        },
        {
            "opp": _make_extraction(
                title="Completed Application",
                link="https://example.org/done-app",
                score=85,
                deadline="2099-10-15",
            ),
            "msg": {"source": "Portal", "scraped_date": "2026-11-30", "status": "Done"},
        },
    ]

    assert (
        exporter.export_to_excel(opps, output_path=str(xlsx_path), db_path=db_path)
        is True
    )
    assert xlsx_path.exists()

    # Clean tracker via clean_excel.clean_tracker -> persists to SQLite & projects Excel.
    clean_stats = clean_excel.clean_tracker(
        excel_path=str(xlsx_path),
        today=dt.date(2026, 12, 1),
        db_path=db_path,
    )
    assert clean_stats["kept"] == 1
    assert clean_stats["removed_stale"] == 1
    assert clean_stats["removed_red"] == 1
    assert clean_stats["archived_done"] == 1

    # Update remaining active row via deep_evaluator.save_df_safely.
    saved = deep_evaluator.save_df_safely(
        {
            "https://careers.cern/theory": {
                "Category": "Green",
                "Match Score": 96,
                "AI Rationale": "Verified on official CERN portal.",
                "Action Items": "Submit before Jan 15.",
                "Deadline": "2099-12-31",
                "Funding": "Fully Funded",
                "Deep Checked": "Yes",
            }
        },
        excel_path=str(xlsx_path),
        db_path=db_path,
    )
    assert saved is True

    # Delete Excel completely and rebuild cleanly from SQLite via export_excel.
    xlsx_path.unlink()
    assert not xlsx_path.exists()

    assert export_excel.main(["--output", str(xlsx_path), "--db", db_path]) == 0
    assert xlsx_path.exists()

    wb = openpyxl.load_workbook(xlsx_path)
    try:
        active_ws = wb[wb.sheetnames[0]]
        assert active_ws.max_row == 2
        headers = [active_ws.cell(row=1, column=c).value for c in range(1, active_ws.max_column + 1)]
        assert active_ws.cell(row=2, column=headers.index("Title") + 1).value == "CERN Theoretical Fellowship"
        assert active_ws.cell(row=2, column=headers.index("Match Score") + 1).value == 96
        assert active_ws.cell(row=2, column=headers.index("Deep Checked") + 1).value == "Yes"

        assert "Archive_Done_Applied" in wb.sheetnames
        arch_ws = wb["Archive_Done_Applied"]
        assert arch_ws.max_row == 2
        assert arch_ws.cell(row=2, column=headers.index("Title") + 1).value == "Completed Application"
    finally:
        wb.close()


def test_a3_write_boundary_no_raw_opportunity_sql_outside_store() -> None:
    pattern = re.compile(
        r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+opportunities\b",
        re.IGNORECASE,
    )
    violations: list[str] = []

    for py_file in sorted(SRC_DIR.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        if rel.startswith("src/store/") or rel == "src/core/store.py":
            continue
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                violations.append(f"{rel}:{lineno}: {line.strip()}")

    assert not violations, (
        "Raw SQL mutations on `opportunities` found outside src/store/ and src/core/store.py:\n"
        + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# A4: src/analytics/
# ---------------------------------------------------------------------------


def test_a4_export_parquet_lake_empty_and_populated(tmp_path: Path) -> None:
    empty_db = str(tmp_path / "empty.db")
    empty_lake = tmp_path / "empty_lake"
    migrate.apply_migrations(empty_db)

    empty_counts = build_marts.export_parquet_lake(db_path=empty_db, lake_dir=empty_lake)
    assert set(empty_counts.keys()) == set(build_marts.ANALYTICAL_TABLES)
    assert all(count == 0 for count in empty_counts.values())
    for table_name in build_marts.ANALYTICAL_TABLES:
        parquet_file = empty_lake / f"{table_name}.parquet"
        assert parquet_file.exists()
        assert pq.read_table(parquet_file).num_rows == 0
    assert list(empty_lake.glob("*.tmp")) == []

    # Populated DB
    pop_db = str(tmp_path / "pop.db")
    pop_lake = tmp_path / "pop_lake"
    writer.upsert_opportunities(
        [
            {
                "Title": "CERN Theory",
                "Link": "https://careers.cern/theory",
                "Web Source": "ProFellow",
                "Match Score": 95,
                "Deadline": "2026-12-05",
                "Status": "Active",
            },
            {
                "Title": "ICTP Diploma",
                "Link": "https://www.ictp.it/diploma",
                "Web Source": "ProFellow",
                "Match Score": 82,
                "Deadline": "2026-12-20",
                "Status": "Applied",
                "archive_done": 1,
            },
            {
                "Title": "DAAD MSc",
                "Link": "https://www.daad.de/msc",
                "Web Source": "DAAD",
                "Match Score": 65,
                "Deadline": "Rolling",
                "Status": "Active",
            },
        ],
        db_path=pop_db,
        evaluation_model="test_eval",
    )
    writer.sync_sources(
        {"profellow": {"key": "profellow", "name": "ProFellow"}},
        db_path=pop_db,
    )
    writer.record_source_observations(
        [
            {
                "canonical_key": "https://careers.cern/theory",
                "source_key": "profellow",
                "source_name": "ProFellow",
                "source_url": "https://profellow.com/cern",
            }
        ],
        db_path=pop_db,
    )
    queue.enqueue_items(
        [
            {"url": "https://example.org/q1", "title": "Q1", "source": "profellow"},
            {"url": "https://example.org/q2", "title": "Q2", "source": "profellow"},
        ],
        db_path=pop_db,
    )
    claimed = queue.claim_batch("w1", limit=1, db_path=pop_db)
    queue.ack_items([claimed[0]["item_hash"]], status="done", db_path=pop_db)

    counts = build_marts.export_parquet_lake(db_path=pop_db, lake_dir=pop_lake)
    assert counts["opportunities"] == 3
    assert counts["evaluations"] == 3
    assert counts["sources"] == 1
    assert counts["source_observations"] == 1
    assert counts["ingest_queue"] == 2
    assert counts["processed_hashes"] >= 1
    assert list(pop_lake.glob("*.tmp")) == []

    # Verify DuckDB can query all exported Parquet files directly.
    con = duckdb.connect(":memory:")
    try:
        for table_name in build_marts.ANALYTICAL_TABLES:
            p = (pop_lake / f"{table_name}.parquet").as_posix()
            n = con.execute(f"SELECT COUNT(*) FROM read_parquet('{p}')").fetchone()[0]
            assert n == counts[table_name]
    finally:
        con.close()


def test_a4_duck_marts_and_analytics_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = str(tmp_path / "analytics.db")
    lake_dir = tmp_path / "lake"

    writer.upsert_opportunities(
        [
            {
                "Title": "Overdue Opp",
                "Link": "https://example.org/overdue",
                "Web Source": "profellow",
                "Match Score": 92,
                "Deadline": "2026-11-25",
                "Status": "Active",
            },
            {
                "Title": "Due 7d Opp",
                "Link": "https://example.org/due7",
                "Web Source": "profellow",
                "Match Score": 85,
                "Deadline": "2026-12-06",
                "Status": "Done",
                "archive_done": 0,
            },
            {
                "Title": "Due 30d Opp",
                "Link": "https://example.org/due30",
                "Web Source": "daad",
                "Match Score": 74,
                "Deadline": "2026-12-20",
                "Status": "Active",
            },
            {
                "Title": "Due Later Opp",
                "Link": "https://example.org/duelater",
                "Web Source": "daad",
                "Match Score": 61,
                "Deadline": "2027-03-01",
                "Status": "Active",
            },
            {
                "Title": "Rolling Opp",
                "Link": "https://example.org/rolling",
                "Web Source": "daad",
                "Match Score": 45,
                "Deadline": "Rolling",
                "Status": "Active",
            },
            {
                "Title": "Archived Applied Opp",
                "Link": "https://example.org/archived",
                "Web Source": "profellow",
                "Match Score": 55,
                "Deadline": "2026-12-03",
                "Status": "Applied",
                "archive_done": 1,
            },
        ],
        db_path=db_path,
        evaluation_model="test_eval",
    )
    writer.sync_sources(
        {
            "profellow": {"key": "profellow", "name": "ProFellow"},
            "daad": {"key": "daad", "name": "DAAD"},
        },
        db_path=db_path,
    )
    writer.record_source_observations(
        [
            {"canonical_key": "https://example.org/overdue", "source_key": "profellow"},
            {"canonical_key": "https://example.org/due7", "source_key": "profellow"},
            {"canonical_key": "https://example.org/due30", "source_key": "daad"},
        ],
        db_path=db_path,
    )
    writer.update_opportunity_status(
        canonical_key="https://example.org/archived",
        status="Applied",
        archive_done=True,
        suppress=True,
        db_path=db_path,
    )
    queue.enqueue_items(
        [
            {"url": "https://example.org/q-done", "title": "Q Done", "source": "profellow"},
            {"url": "https://example.org/q-dead", "title": "Q Dead", "source": "daad"},
        ],
        db_path=db_path,
    )
    batch = queue.claim_batch("worker-a", limit=2, db_path=db_path)
    by_source = {b["source"]: b["item_hash"] for b in batch}
    queue.ack_items([by_source["profellow"]], status="done", db_path=db_path)
    queue.fail_item(by_source["daad"], error="boom", requeue=False, db_path=db_path)

    # Build via CLI
    assert (
        analytics_cli.main(
            ["build", "--db", db_path, "--lake-dir", str(lake_dir), "--json"]
        )
        == 0
    )
    build_json = json.loads(capsys.readouterr().out)
    assert build_json["opportunities"] == 6

    # Funnel mart
    funnel = duck.mart_source_funnel(lake_dir)
    funnel_by_src = {row["source"]: row for row in funnel}
    assert funnel_by_src["profellow"]["total_opportunities"] == 3
    assert funnel_by_src["profellow"]["active_count"] == 2
    assert funnel_by_src["profellow"]["archived_count"] == 1
    assert funnel_by_src["profellow"]["qualified_count"] == 2
    assert funnel_by_src["profellow"]["done_applied_count"] == 2
    assert funnel_by_src["daad"]["total_opportunities"] == 3
    assert funnel_by_src["daad"]["qualified_count"] == 1

    # Score distribution mart
    scores = duck.mart_score_distribution(lake_dir)
    assert [row["bucket"] for row in scores] == [
        "90-100",
        "80-89",
        "70-79",
        "60-69",
        "50-59",
        "<50",
    ]
    assert all(row["count"] == 1 for row in scores)

    # Deadline calendar mart (excludes archived row)
    deadlines = duck.mart_deadline_calendar(lake_dir, today="2026-12-01")
    dl_by_bucket = {row["bucket"]: row for row in deadlines}
    assert dl_by_bucket["overdue"]["count"] == 1
    assert dl_by_bucket["due_7d"]["count"] == 1
    assert dl_by_bucket["due_30d"]["count"] == 1
    assert dl_by_bucket["due_later"]["count"] == 1
    assert dl_by_bucket["rolling"]["count"] == 1
    assert "Overdue Opp" in dl_by_bucket["overdue"]["sample_programs"]

    # Dup rate mart
    dups = duck.mart_dup_rate(lake_dir)
    dups_by_src = {row["source"]: row for row in dups}
    assert dups_by_src["ProFellow"]["opportunity_count"] == 3
    assert dups_by_src["ProFellow"]["observation_count"] == 2
    assert dups_by_src["ProFellow"]["suppressed_count"] >= 1
    assert dups_by_src["ProFellow"]["queue_total"] == 1
    assert dups_by_src["ProFellow"]["queue_done"] == 1
    assert dups_by_src["DAAD"]["queue_total"] == 1
    assert dups_by_src["DAAD"]["queue_failed"] == 1

    # CLI commands with --json
    for subcmd, extra in [
        ("funnel", []),
        ("scores", []),
        ("deadlines", ["--today", "2026-12-01"]),
        ("dups", []),
    ]:
        code = analytics_cli.main([subcmd, "--lake-dir", str(lake_dir), *extra, "--json"])
        assert code == 0
        parsed = json.loads(capsys.readouterr().out)
        assert isinstance(parsed, list) and len(parsed) >= 1


# ---------------------------------------------------------------------------
# A5: identity.py & reconcile_db.py
# ---------------------------------------------------------------------------


def test_a5_candidate_hashes_deterministic_and_covers_aliases() -> None:
    url = "https://example.org/scholarships/hep-fellowship/?utm_source=feed&ref=rss&page=2"
    title = "HEP Fellowship - Geneva"
    hashes_a = identity.candidate_hashes(url=url, program_name=title, source="HussainSilat")
    hashes_b = identity.candidate_hashes(url=url, program_name=title, source="HussainSilat")

    assert hashes_a == hashes_b
    assert len(hashes_a) == len(set(hashes_a))

    # Canonical URL (tracking params stripped)
    canon_url = http_client.canonicalize_url(url)
    assert identity.raw_md5(canon_url) in hashes_a

    # Full query stripping
    assert identity.raw_md5("https://example.org/scholarships/hep-fellowship") in hashes_a

    # Scheme swap (https -> http)
    assert identity.raw_md5("http://example.org/scholarships/hep-fellowship") in hashes_a
    assert identity.raw_md5("http://example.org/scholarships/hep-fellowship?page=2") in hashes_a

    # Legacy title prefixes
    for prefix in ("[GS]", "[GSS]", "[HS]", "[CS]", "[CTS]", "[OG]"):
        assert identity.raw_md5(f"{prefix} {title}") in hashes_a

    # CatchThatScholarship & Italy_Uni legacy aliases
    assert identity.raw_md5(f"catch_{title}") in hashes_a
    assert identity.raw_md5(f"Italy_Uni_HEP Fellowship_{url}") in hashes_a


def test_a5_reconcile_preserves_suppressed_consolidated_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = str(data_dir / "processed_history.db")
    xlsx_path = tmp_path / "tracker.xlsx"
    backlog_path = data_dir / "scraped_backlog.json"

    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(data_dir),
        DB_FILE=db_path,
        PROCESSED_SQLITE_DB=db_path,
        BACKLOG_FILE=str(backlog_path),
        EXCEL_FILE=str(xlsx_path),
        OUTPUT_EXCEL_FILE=str(xlsx_path),
    )

    active_df = pd.DataFrame(
        [
            {
                "Category": "Green",
                "Title": "Active Physics Grant",
                "Link": "https://example.org/active-grant",
                "Web Source": "ProFellow",
                "Institution/Country": "ETH Zurich",
                "Match Score": 88,
                "Status": "Active",
            }
        ]
    )
    arch_df = pd.DataFrame(
        [
            {
                "Category": "Green",
                "Title": "Archived Applied Grant",
                "Link": "https://example.org/archived-grant",
                "Web Source": "Seed",
                "Institution/Country": "CERN",
                "Match Score": 90,
                "Status": "Applied",
            }
        ]
    )
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as xw:
        active_df.to_excel(xw, sheet_name="Opportunities", index=False)
        arch_df.to_excel(xw, sheet_name="Archive_Done_Applied", index=False)

    migrate.apply_migrations(db_path)

    suppressed_url = "https://example.org/suppressed-deleted?utm_source=abc"
    supp_hashes = identity.candidate_hashes(
        url=suppressed_url,
        program_name="Deleted Scholarship",
        source="ProFellow",
    )
    orphan_hash = identity.raw_md5("https://example.org/orphan-never-exported")

    conn = sqlite3.connect(db_path)
    try:
        conn.executemany(
            "INSERT INTO suppressed_hashes (hash, canonical_key, reason, created_at) VALUES (?, ?, ?, ?)",
            [
                (h, "https://example.org/suppressed-deleted", "deleted", "2026-12-01T00:00:00Z")
                for h in supp_hashes
            ],
        )
        conn.execute("INSERT INTO processed_hashes (hash) VALUES (?)", (orphan_hash,))
        conn.commit()
    finally:
        conn.close()

    backlog_items = [
        {"link": "http://example.org/suppressed-deleted", "text": "Deleted Scholarship"},
        {"link": "https://example.org/brand-new-unseen", "text": "Brand New Unseen"},
    ]
    backlog_path.write_text(json.dumps(backlog_items), encoding="utf-8")

    result = reconcile_db.reconcile(
        excel_path=str(xlsx_path),
        db_path=db_path,
        backlog_path=str(backlog_path),
    )
    assert result["suppressed"] == len(supp_hashes)
    assert result["removed"] == 1
    assert result["pruned_backlog"] == 1
    assert result["kept"] >= len(supp_hashes)

    conn = sqlite3.connect(db_path)
    try:
        supp_after = {r[0] for r in conn.execute("SELECT hash FROM suppressed_hashes").fetchall()}
        proc_after = {r[0] for r in conn.execute("SELECT hash FROM processed_hashes").fetchall()}
        assert supp_after == set(supp_hashes)
        assert orphan_hash not in proc_after
        assert set(supp_hashes).issubset(proc_after)
        assert identity.raw_md5("https://example.org/active-grant") in proc_after
        assert identity.raw_md5("https://example.org/archived-grant") in proc_after
    finally:
        conn.close()

    remaining_backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
    assert len(remaining_backlog) == 1
    assert remaining_backlog[0]["link"] == "https://example.org/brand-new-unseen"


# ---------------------------------------------------------------------------
# E1: queue.py Multi-Process Concurrency & Lifecycle
# ---------------------------------------------------------------------------


def test_e1_multiprocess_queue_3_workers_150_items_zero_duplicates(tmp_path: Path) -> None:
    db_path = str(tmp_path / "mp_queue.db")
    migrate.apply_migrations(db_path)

    items = [
        {
            "url": f"https://example.org/scholarships/item-{i:03d}",
            "title": f"Scholarship Item {i:03d}",
            "source": "profellow",
            "text": f"Details for item {i:03d}",
        }
        for i in range(150)
    ]
    enq = queue.enqueue_items(items, db_path=db_path)
    assert enq["enqueued"] == 150

    ctx = multiprocessing.get_context("spawn")
    result_q = ctx.Queue()
    workers = [
        ctx.Process(
            target=_mp_queue_worker,
            args=(f"worker-{idx}", db_path, result_q),
        )
        for idx in range(3)
    ]

    for proc in workers:
        proc.start()
    for proc in workers:
        proc.join(timeout=60)
        assert proc.exitcode == 0, f"Worker {proc.name} exited with {proc.exitcode}"

    results = [result_q.get(timeout=10) for _ in range(3)]
    for res in results:
        assert res["error"] is None, res["error"]

    per_worker_lists = [res["hashes"] for res in results]
    total_claimed = sum(len(lst) for lst in per_worker_lists)
    union_hashes = set().union(*per_worker_lists)

    assert total_claimed == 150
    assert len(union_hashes) == 150

    stats = queue.queue_stats(db_path)
    assert stats["done"] == 150
    assert stats.get("pending", 0) == 0
    assert stats.get("leased", 0) == 0


def test_e1_expired_lease_reclamation_fail_transitions_and_backlog_migration(
    tmp_path: Path,
) -> None:
    db_path = str(tmp_path / "lifecycle.db")
    migrate.apply_migrations(db_path)

    queue.enqueue_items(
        [
            {"url": "https://example.org/lease-exp", "title": "Lease Exp", "source": "s1"},
            {"url": "https://example.org/retry-dead", "title": "Retry Dead", "source": "s1"},
        ],
        db_path=db_path,
    )

    # Claim with 0-second lease so it expires immediately.
    batch1 = queue.claim_batch("worker-1", limit=1, lease_seconds=0, db_path=db_path)
    assert len(batch1) == 1
    assert batch1[0]["attempts"] == 1
    expired_hash = batch1[0]["item_hash"]

    # Another worker reclaims the expired lease.
    reclaimed = queue.claim_batch("worker-2", limit=1, lease_seconds=60, db_path=db_path)
    assert len(reclaimed) == 1
    assert reclaimed[0]["item_hash"] == expired_hash
    assert reclaimed[0]["attempts"] == 2
    assert reclaimed[0]["lease_owner"] == "worker-2"
    queue.ack_items([expired_hash], status="done", db_path=db_path)

    # fail_item retry -> dead-letter transition
    assert queue.fail_item("nonexistent-hash", db_path=db_path) == "missing"

    batch2 = queue.claim_batch("worker-2", limit=1, lease_seconds=60, db_path=db_path)
    assert len(batch2) == 1
    retry_hash = batch2[0]["item_hash"]
    assert batch2[0]["attempts"] == 1

    # First failure with max_attempts=2 -> requeued
    assert (
        queue.fail_item(retry_hash, error="transient_429", requeue=True, max_attempts=2, db_path=db_path)
        == "requeued"
    )
    assert queue.queue_stats(db_path).get("pending", 0) == 1

    # Re-claim (attempts=2) and fail again -> dead
    batch3 = queue.claim_batch("worker-3", limit=1, lease_seconds=60, db_path=db_path)
    assert len(batch3) == 1
    assert batch3[0]["attempts"] == 2
    assert (
        queue.fail_item(retry_hash, error="fatal_parse", requeue=True, max_attempts=2, db_path=db_path)
        == "dead"
    )
    assert queue.claim_batch("worker-3", limit=5, lease_seconds=60, db_path=db_path) == []

    # migrate_json_backlog idempotency + duplicate skipping
    backlog_json = tmp_path / "scraped_backlog.json"
    backlog_json.write_text(
        json.dumps(
            [
                {"url": "https://example.org/lease-exp", "title": "Already Done"},
                {"url": "https://example.org/from-json-1", "title": "JSON One"},
                {"url": "https://example.org/from-json-2", "title": "JSON Two"},
            ]
        ),
        encoding="utf-8",
    )

    mig1 = queue.migrate_json_backlog(json_path=str(backlog_json), db_path=db_path)
    assert mig1 == {
        "loaded": 3,
        "enqueued": 2,
        "duplicates_skipped": 1,
        "suppressed_skipped": 0,
    }

    mig2 = queue.migrate_json_backlog(json_path=str(backlog_json), db_path=db_path)
    assert mig2 == {
        "loaded": 3,
        "enqueued": 0,
        "duplicates_skipped": 3,
        "suppressed_skipped": 0,
    }
