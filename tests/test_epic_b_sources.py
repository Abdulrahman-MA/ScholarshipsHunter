"""Comprehensive offline test suite for Epic B source registry, provenance, and backfill (B1-B3).

All tests are 100% offline and isolated via tmp_path / monkeypatch so repo
data/portal_sources.json and data/processed_history.db are never read or mutated.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src import main as src_main
from src.core import config as src_config
from src.core import http_client, portal_sources, queue_store
from src.desktop import runner
from src.scrapers import portal_feeds
from src.sources import backfill, cli as sources_cli, provenance, registry
from src.store import identity, migrate


def _patch_all_configs(monkeypatch: pytest.MonkeyPatch, **attrs: Any) -> None:
    """Patch config attributes on both src.core.config and core.config if loaded."""
    targets = [src_config]
    core_cfg = sys.modules.get("core.config")
    if core_cfg is not None and core_cfg is not src_config:
        targets.append(core_cfg)
    for cfg in targets:
        for key, val in attrs.items():
            monkeypatch.setattr(cfg, key, val, raising=False)


def _isolate_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Path]:
    """Isolate DB, backlog, portals JSON, seed links, and excel paths into tmp_path."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "processed_history.db"
    backlog_path = data_dir / "scraped_backlog.json"
    portals_path = data_dir / "portal_sources.json"
    seeds_path = data_dir / "seed_links.txt"
    excel_path = tmp_path / "scholarships_tracker.xlsx"

    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(data_dir),
        PROCESSED_SQLITE_DB=str(db_path),
        DB_FILE=str(db_path),
        BACKLOG_FILE=str(backlog_path),
        PORTAL_SOURCES_FILE=str(portals_path),
        SEED_LINKS_FILE=str(seeds_path),
        OUTPUT_EXCEL_FILE=str(excel_path),
    )
    for qmod_name in ("src.core.queue_store", "core.queue_store"):
        qmod = sys.modules.get(qmod_name)
        if qmod is not None:
            monkeypatch.setattr(qmod, "DB_FILE", str(db_path), raising=False)
            monkeypatch.setattr(qmod, "BACKLOG_FILE", str(backlog_path), raising=False)

    return {
        "data_dir": data_dir,
        "db": db_path,
        "backlog": backlog_path,
        "portals": portals_path,
        "seeds": seeds_path,
        "excel": excel_path,
    }


def _seed_provenance_db(db_path: Path) -> dict[str, str]:
    """Create and populate a temp SQLite DB for B1 provenance and B2 pruning tests."""
    migrate.apply_migrations(str(db_path))
    conn = sqlite3.connect(str(db_path))
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    earlier = "2026-11-01T08:00:00+00:00"
    later = "2026-11-05T14:00:00+00:00"

    ckeys: dict[str, str] = {}
    with conn:
        for i in range(1, 6):
            url = f"https://opportunitygenie.org/opportunities/physics-fellowship-{i}"
            title = f"Theoretical Physics Fellowship {i}"
            inst = f"Institute {i}"
            ckey_direct = identity.canonical_key_for_row(url, title, inst)
            ckeys[f"direct_{i}"] = ckey_direct
            conn.execute(
                """
                INSERT INTO opportunities (
                    canonical_key, category, title, opp_type, deadline, funding, fields,
                    link, canonical_url, action_items, institution, scraped_date,
                    web_source, match_score, ai_rationale, deep_checked, status, archived,
                    raw_hash, notes, created_at, updated_at
                ) VALUES (?, 'Green', ?, 'Fellowship', '2099-12-31', 'Fully Funded', 'Physics',
                          ?, ?, 'Apply online', ?, '2026-11-01',
                          'OpportunityGenie', 85, 'Strong fit', 'Yes', 'Active', 0,
                          ?, '', ?, ?)
                """,
                (
                    ckey_direct,
                    title,
                    url,
                    http_client.canonicalize_url(url),
                    inst,
                    f"hash_direct_{i}",
                    earlier,
                    earlier,
                ),
            )

            # Overlapping aggregator item referencing the same canonical URL and title
            agg_ckey = f"agg_fully_{i}"
            ckeys[f"agg_{i}"] = agg_ckey
            conn.execute(
                """
                INSERT INTO opportunities (
                    canonical_key, category, title, opp_type, deadline, funding, fields,
                    link, canonical_url, action_items, institution, scraped_date,
                    web_source, match_score, ai_rationale, deep_checked, status, archived,
                    raw_hash, notes, created_at, updated_at
                ) VALUES (?, 'Green', ?, 'Fellowship', '2099-12-31', 'Fully Funded', 'Physics',
                          ?, ?, 'Apply online', ?, '2026-11-05',
                          'Fully Scholarships', 82, 'Strong fit', 'Yes', 'Active', 0,
                          ?, '', ?, ?)
                """,
                (
                    agg_ckey,
                    title,
                    url,
                    http_client.canonicalize_url(url),
                    inst,
                    f"hash_agg_{i}",
                    later,
                    later,
                ),
            )

            conn.execute(
                """
                INSERT INTO source_observations (
                    canonical_key, source_key, source_name, source_url, official_url, published_at, observed_at
                ) VALUES (?, 'opportunitygenie', 'OpportunityGenie', ?, ?, ?, ?)
                """,
                (ckey_direct, url, url, earlier, earlier),
            )
            conn.execute(
                """
                INSERT INTO source_observations (
                    canonical_key, source_key, source_name, source_url, official_url, published_at, observed_at
                ) VALUES (?, 'fullyscholarships', 'Fully Scholarships', ?, ?, ?, ?)
                """,
                (
                    agg_ckey,
                    f"https://fullyscholarships.com/post-{i}",
                    url,
                    later,
                    later,
                ),
            )

        # Unique qualified item only found via Global Gleaning
        unique_url = "https://unique-university.example.edu/msc-hep-award"
        unique_title = "Unique HEP Master Scholarship 2027"
        unique_ckey = identity.canonical_key_for_row(unique_url, unique_title, "Unique University")
        ckeys["unique_portal"] = unique_ckey
        conn.execute(
            """
            INSERT INTO opportunities (
                canonical_key, category, title, opp_type, deadline, funding, fields,
                link, canonical_url, action_items, institution, scraped_date,
                web_source, match_score, ai_rationale, deep_checked, status, archived,
                raw_hash, notes, created_at, updated_at
            ) VALUES (?, 'Green', ?, 'MSc', '2099-11-01', 'Fully Funded', 'HEP',
                      ?, ?, 'Apply', 'Unique University', '2026-11-06',
                      'Global Gleaning', 91, 'Direct match', 'Yes', 'Active', 0,
                      'hash_unique_1', '', ?, ?)
            """,
            (
                unique_ckey,
                unique_title,
                unique_url,
                http_client.canonicalize_url(unique_url),
                now_iso,
                now_iso,
            ),
        )
        conn.execute(
            """
            INSERT INTO source_observations (
                canonical_key, source_key, source_name, source_url, official_url, published_at, observed_at
            ) VALUES (?, 'globalgleaning', 'Global Gleaning', ?, ?, ?, ?)
            """,
            (
                unique_ckey,
                "https://globalgleaning.com/unique-hep-2027/",
                unique_url,
                now_iso,
                now_iso,
            ),
        )
    conn.close()
    return ckeys


# ---------------------------------------------------------------------------
# 1. registry.py & src/main.py (B2)
# ---------------------------------------------------------------------------


def test_registry_crud_filtering_hosts_and_normalization(tmp_path: Path) -> None:
    portals_path = tmp_path / "portal_sources.json"

    # Loading missing path yields defaults with provenance fields populated
    defaults = registry.load_portals(str(portals_path))
    assert "fullyscholarships" in defaults
    assert "inspirehep" in defaults
    assert defaults["fullyscholarships"]["overlap_rate"] is None
    assert defaults["fullyscholarships"]["notes"] == ""

    # Customize and save atomically
    custom = {
        "custom_agg": {
            "key": "custom_agg",
            "name": "Custom Aggregator Portal",
            "base_url": "https://www.custom-agg.example.org",
            "mode": "wp_rest",
            "origin_type": "aggregator_portal",
            "is_aggregator_host": True,
            "enabled": True,
            "source_aliases": ["Custom Agg Alias"],
        },
        "disabled_direct": {
            "key": "disabled_direct",
            "name": "Disabled Direct Feed",
            "base_url": "https://direct.example.edu",
            "mode": "direct_html_index",
            "origin_type": "direct_university",
            "is_aggregator_host": False,
            "enabled": False,
        },
    }
    saved = registry.save_portals(custom, path=str(portals_path))
    assert Path(saved).exists()

    loaded_all = registry.load_portals(str(portals_path), include_disabled=True)
    assert loaded_all["custom_agg"]["enabled"] is True
    assert loaded_all["disabled_direct"]["enabled"] is False

    loaded_enabled = registry.load_portals(str(portals_path), include_disabled=False)
    assert "custom_agg" in loaded_enabled
    assert "disabled_direct" not in loaded_enabled

    direct_enabled = registry.load_enabled_portals(
        str(portals_path),
        origin_types=["direct_funding_agency", "direct_university"],
    )
    assert "inspirehep" in direct_enabled
    assert "custom_agg" not in direct_enabled
    assert "disabled_direct" not in direct_enabled

    single_origin = registry.load_enabled_portals(str(portals_path), origin_types="direct_funding_agency")
    assert "cern_careers" in single_origin
    assert "ictp" not in single_origin

    all_sources = registry.load_all_sources(str(portals_path))
    for direct_key in ("opportunitygenie", "catchthatscholarship", "gradschoolshopper", "profellow"):
        assert direct_key in all_sources

    agg_hosts = registry.get_aggregator_hosts(str(portals_path))
    assert "custom-agg.example.org" in agg_hosts
    assert "fullyscholarships.com" in agg_hosts
    assert "hussainsilat.com" in agg_hosts
    assert "tinyurl.com" in agg_hosts
    assert "inspirehep.net" not in agg_hosts
    assert "careers.cern" not in agg_hosts

    # Source key normalization invariants
    assert registry.normalize_source_key("") == "unknown"
    assert registry.normalize_source_key("Bright Scholarship (WhatsApp)") == "legacy_whatsapp_bright_scholarship"
    assert registry.normalize_source_key("Bright Scholarship", portals=loaded_all) == "brightscholarship"
    assert registry.normalize_source_key("Custom Agg Alias", portals=loaded_all) == "custom_agg"
    assert registry.normalize_source_key("AIP GradSchoolShopper", portals=loaded_all) == "gradschoolshopper"
    assert registry.normalize_source_key("https://www.inspirehep.net/jobs/999", portals=loaded_all) == "inspirehep"


def test_registry_apply_pruning_policy_dry_run_and_apply(tmp_path: Path) -> None:
    portals_path = tmp_path / "portal_sources.json"
    portals = registry.load_portals(str(portals_path))
    registry.save_portals(portals, path=str(portals_path))
    before_bytes = portals_path.read_bytes()

    provenance_rows = [
        {
            "source_key": "fullyscholarships",
            "total_items": 8,
            "overlap_rate": 0.875,
            "unique_qualified_yield": 0,
            "duplicate_of": "opportunitygenie",
            "median_lag_days": 3.5,
        },
        {
            "source_key": "globalgleaning",
            "total_items": 6,
            "overlap_rate": 0.8333,
            "unique_qualified_yield": 1,
            "duplicate_of": "opportunitygenie",
            "median_lag_days": 2.0,
        },
        {
            "source_key": "brightscholarship",
            "total_items": 4,
            "overlap_rate": 1.0,
            "unique_qualified_yield": 0,
            "duplicate_of": "opportunitygenie",
            "median_lag_days": 1.0,
        },
    ]

    # Dry run flags candidate but leaves file and enabled flags intact
    dry_res = registry.apply_pruning_policy(
        registry.load_portals(str(portals_path)),
        provenance_rows,
        apply=False,
        path=str(portals_path),
    )
    assert dry_res["applied"] is False
    assert dry_res["saved_path"] is None
    assert dry_res["candidates"] == ["fullyscholarships"]
    assert dry_res["disabled"] == []
    assert portals_path.read_bytes() == before_bytes
    assert registry.load_portals(str(portals_path))["fullyscholarships"]["enabled"] is True

    # Apply persists enabled=False for redundant aggregator only
    apply_res = registry.apply_pruning_policy(
        registry.load_portals(str(portals_path)),
        provenance_rows,
        apply=True,
        path=str(portals_path),
    )
    assert apply_res["applied"] is True
    assert apply_res["candidates"] == ["fullyscholarships"]
    assert apply_res["disabled"] == ["fullyscholarships"]
    assert apply_res["saved_path"] == str(portals_path)

    reloaded = registry.load_portals(str(portals_path))
    assert reloaded["fullyscholarships"]["enabled"] is False
    assert reloaded["fullyscholarships"]["overlap_rate"] == 0.875
    assert reloaded["fullyscholarships"]["duplicate_of"] == "opportunitygenie"
    assert reloaded["globalgleaning"]["enabled"] is True
    assert reloaded["brightscholarship"]["enabled"] is True


def test_main_is_aggregator_url_uses_registry_dynamically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main_source = (REPO_ROOT / "src" / "main.py").read_text(encoding="utf-8")
    assert "AGGREGATOR_HOSTS" not in main_source
    assert not hasattr(src_main, "AGGREGATOR_HOSTS")

    paths = _isolate_runtime(monkeypatch, tmp_path)
    portals = {
        "dynamic_agg": {
            "key": "dynamic_agg",
            "name": "Dynamic Agg",
            "base_url": "https://dynamic-agg.example.org",
            "mode": "wp_rest",
            "origin_type": "aggregator_portal",
            "is_aggregator_host": True,
            "enabled": True,
        }
    }
    registry.save_portals(portals, path=str(paths["portals"]))
    monkeypatch.setattr(src_main, "portal_sources", portal_sources)

    assert src_main._is_aggregator_url("https://dynamic-agg.example.org/fellowship") is True
    assert src_main._is_aggregator_url("https://sub.dynamic-agg.example.org/fellowship") is True
    assert src_main._is_aggregator_url("https://tinyurl.com/some-link") is True
    assert src_main._is_aggregator_url("https://inspirehep.net/jobs/12345") is False
    assert src_main._is_aggregator_url("https://careers.cern/postings/1") is False
    assert src_main._is_aggregator_url("ftp://dynamic-agg.example.org/file") is False
    assert src_main._is_aggregator_url("") is False


# ---------------------------------------------------------------------------
# 2. provenance.py (B1)
# ---------------------------------------------------------------------------


def test_provenance_missing_db_is_read_safe_and_does_not_create_file(tmp_path: Path) -> None:
    missing_db = tmp_path / "nonexistent_history.db"
    portals_path = tmp_path / "portal_sources.json"
    seeds_path = tmp_path / "seed_links.txt"
    seeds_path.write_text("", encoding="utf-8")

    assert not missing_db.exists()
    report = provenance.measure_source_provenance(
        db_path=str(missing_db),
        json_path=str(portals_path),
        seed_path=str(seeds_path),
    )
    assert not missing_db.exists()
    assert report["total_opportunities"] == 0
    assert report["total_observations"] == 0
    assert report["summary"]["observed_sources"] == 0
    assert report["summary"]["candidate_disable_keys"] == []


def test_provenance_metrics_and_markdown_report(tmp_path: Path) -> None:
    db_path = tmp_path / "provenance.db"
    portals_path = tmp_path / "portal_sources.json"
    seeds_path = tmp_path / "seed_links.txt"
    report_path = tmp_path / "reports" / "source_provenance.md"

    registry.save_portals(registry.load_portals(None), path=str(portals_path))
    seeds_path.write_text(
        "https://fullyscholarships.com/sample-1/\nhttps://globalgleaning.com/sample-2/\n",
        encoding="utf-8",
    )
    _seed_provenance_db(db_path)

    report = provenance.measure_source_provenance(
        db_path=str(db_path),
        json_path=str(portals_path),
        seed_path=str(seeds_path),
    )
    assert report["total_opportunities"] == 11
    assert report["total_observations"] == 11
    assert report["direct_opportunity_count"] == 5

    by_key = {row["source_key"]: row for row in report["sources"]}
    fully = by_key["fullyscholarships"]
    assert fully["total_items"] == 5
    assert fully["overlap_rate"] == 1.0
    assert fully["unique_qualified_yield"] == 0
    assert fully["duplicate_of"] == "opportunitygenie"
    assert fully["recommendation"] == "candidate_disable"
    assert fully["median_lag_days"] == pytest.approx(4.0, abs=0.01)

    genie = by_key["opportunitygenie"]
    assert genie["total_items"] == 5
    assert genie["unique_qualified_yield"] == 5
    assert genie["recommendation"] == "keep_direct"

    gleaning = by_key["globalgleaning"]
    assert gleaning["total_items"] == 1
    assert gleaning["unique_qualified_yield"] == 1
    assert gleaning["recommendation"] == "keep_portal"

    assert report["summary"]["candidate_disable_keys"] == ["fullyscholarships"]

    written = provenance.write_provenance_report(
        str(report_path),
        db_path=str(db_path),
        json_path=str(portals_path),
        seed_path=str(seeds_path),
    )
    assert Path(written["output_path"]).exists()
    md = report_path.read_text(encoding="utf-8")
    assert "# Source Provenance Report" in md
    assert "`fullyscholarships`" in md
    assert "| fullyscholarships |" in md
    assert "candidate_disable" in md
    assert "## Seed Links Host Breakdown" in md


# ---------------------------------------------------------------------------
# 3. backfill.py (B3)
# ---------------------------------------------------------------------------


def test_backfill_parsers_inspirehep_smartrecruiters_and_html_index() -> None:
    inspire_payload = {
        "hits": {
            "hits": [
                {
                    "id": "2900001",
                    "created": "2026-11-28T10:00:00+00:00",
                    "metadata": {
                        "control_number": 2900001,
                        "position": "PhD Fellowship in Theoretical High-Energy Physics",
                        "institutions": [{"value": "DESY"}, {"value": "University of Hamburg"}],
                        "deadline_date": "2099-03-15",
                        "ranks": ["PHD"],
                        "arxiv_categories": ["hep-th", "hep-ph"],
                        "regions": ["Europe"],
                        "description": "<p>Fully funded doctoral research in particle cosmology.</p>",
                        "urls": [{"value": "https://www.desy.de/career/phd-hep"}],
                    },
                },
                {
                    "id": "2900002",
                    "metadata": {
                        "control_number": 2900002,
                        "position": "Expired Post",
                        "deadline_date": "2020-01-01",
                        "institutions": [{"value": "Old Lab"}],
                    },
                },
            ]
        }
    }
    inspire_items = backfill.parse_inspirehep_records(inspire_payload)
    assert len(inspire_items) == 1
    assert inspire_items[0]["source_key"] == "inspirehep"
    assert inspire_items[0]["link"] == "https://inspirehep.net/jobs/2900001"
    assert inspire_items[0]["official_link"] == "https://www.desy.de/career/phd-hep"
    assert inspire_items[0]["institution"] == "DESY, University of Hamburg"
    assert inspire_items[0]["deadline"] == "2099-03-15"
    assert "inspirehep:2900001" in inspire_items[0]["extra_hashes"]

    sr_payload = {
        "content": [
            {
                "id": "74400001",
                "name": "CERN Technical Student Programme in Physics 2027",
                "postingUrl": "https://jobs.smartrecruiters.com/CERN/74400001-tech",
                "applyUrl": "https://careers.cern/apply/74400001",
                "releasedDate": "2026-11-29T09:00:00.000Z",
                "deadline": "2099-04-01",
                "location": {"city": "Meyrin", "country": "ch"},
                "department": {"label": "Theoretical Physics"},
                "typeOfEmployment": {"label": "Internship"},
                "jobAd": {
                    "sections": {
                        "jobDescription": {"text": "<p>Work on LHC simulation and theory.</p>"}
                    }
                },
            },
            {
                "id": "74400002",
                "name": "Expired CERN Role",
                "deadline": "2021-05-01",
            },
        ]
    }
    sr_items = backfill.parse_smartrecruiters_records(sr_payload)
    assert len(sr_items) == 1
    assert sr_items[0]["source_key"] == "cern_careers"
    assert sr_items[0]["link"] == "https://jobs.smartrecruiters.com/CERN/74400001-tech"
    assert sr_items[0]["official_link"] == "https://careers.cern/apply/74400001"
    assert sr_items[0]["institution"] == "CERN (Meyrin, CH)"
    assert sr_items[0]["deadline"] == "2099-04-01"
    assert "smartrecruiters:CERN:74400001" in sr_items[0]["extra_hashes"]

    html_index = """
    <html><body>
      <nav><a href="/about">About</a><a href="https://external.example.com/jobs/1">Off-domain</a></nav>
      <article class="card">
        <h3>ICTP Postgraduate Diploma in High Energy Physics</h3>
        <p>Full scholarship with travel and monthly stipend. Application Deadline: 2099-05-10.</p>
        <a href="/opportunity/hep-diploma-2027">Read more</a>
      </article>
      <article class="card">
        <h3>Old Expired Workshop</h3>
        <p>Application Deadline: 2020-02-01.</p>
        <a href="/opportunity/old-workshop">Read more</a>
      </article>
      <a href="/opportunity/brochure.pdf">Brochure PDF</a>
    </body></html>
    """
    ictp_cfg = {
        "key": "ictp",
        "name": "ICTP Education & Opportunities",
        "base_url": "https://www.ictp.it",
        "url_filter": ["/opportunity/"],
    }
    html_items = backfill.parse_direct_html_index(
        html_index,
        "https://www.ictp.it/home/education",
        cfg=ictp_cfg,
    )
    assert len(html_items) == 1
    assert html_items[0]["title"] == "ICTP Postgraduate Diploma in High Energy Physics"
    assert html_items[0]["link"] == "https://www.ictp.it/opportunity/hep-diploma-2027"
    assert html_items[0]["deadline"] == "2099-05-10"


def test_backfill_run_and_deduplication_and_coverage_diff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    migrate.apply_migrations(str(paths["db"]))

    portals_subset = {
        "inspirehep": registry.DEFAULT_PORTALS["inspirehep"],
        "cern_careers": registry.DEFAULT_PORTALS["cern_careers"],
    }
    registry.save_portals(portals_subset, path=str(paths["portals"]))

    inspire_json = json.dumps(
        {
            "hits": {
                "hits": [
                    {
                        "id": "5001",
                        "created": "2026-11-30T10:00:00Z",
                        "metadata": {
                            "control_number": 5001,
                            "position": "Master Thesis Fellowship in Lattice QCD",
                            "institutions": [{"value": "CERN"}],
                            "deadline_date": "2099-06-01",
                            "description": "Full funding for computational HEP research.",
                        },
                    }
                ]
            }
        }
    )
    sr_json = json.dumps(
        {
            "content": [
                {
                    "id": "9001",
                    "name": "CERN Summer Student Fellowship 2027",
                    "postingUrl": "https://jobs.smartrecruiters.com/CERN/9001-summer",
                    "applyUrl": "https://careers.cern/apply/9001",
                    "releasedDate": "2026-11-30T11:00:00Z",
                    "deadline": "2099-03-01",
                    "location": {"city": "Geneva", "country": "CH"},
                }
            ]
        }
    )

    def fake_fetch(url: str) -> tuple[str, str, int]:
        if "inspirehep.net" in url:
            return url, inspire_json, 200
        if "smartrecruiters.com" in url:
            return url, sr_json, 200
        return url, "", 404

    res1 = backfill.run_backfill(
        source_keys=["inspirehep", "cern_careers"],
        db_path=str(paths["db"]),
        json_path=str(paths["portals"]),
        limit=10,
        enqueue=True,
        dry_run=False,
        fetch_fn=fake_fetch,
    )
    assert res1["sources_run"] == ["inspirehep", "cern_careers"]
    assert res1["fetched_total"] == 2
    assert res1["observations_recorded"] == 2
    assert res1["enqueued"]["enqueued"] == 2

    conn = sqlite3.connect(str(paths["db"]))
    try:
        sources_count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        obs_count = conn.execute("SELECT COUNT(*) FROM source_observations").fetchone()[0]
        queue_count = conn.execute("SELECT COUNT(*) FROM ingest_queue").fetchone()[0]
    finally:
        conn.close()
    assert sources_count == 2
    assert obs_count == 2
    assert queue_count == 2

    # Second run skips duplicate items in ingest_queue
    res2 = backfill.run_backfill(
        source_keys=["inspirehep", "cern_careers"],
        db_path=str(paths["db"]),
        json_path=str(paths["portals"]),
        limit=10,
        enqueue=True,
        dry_run=False,
        fetch_fn=fake_fetch,
    )
    assert res2["enqueued"]["enqueued"] == 0
    assert res2["enqueued"]["duplicates_skipped"] == 2

    # Marking processed or passing seen_urls causes fetch_upstream_source to skip items upfront
    seen: set[str] = {"https://inspirehep.net/jobs/5001"}
    filtered_by_seen = backfill.fetch_upstream_source(
        portals_subset["inspirehep"],
        seen_urls=seen,
        fetch_fn=fake_fetch,
        db_path=str(paths["db"]),
    )
    assert filtered_by_seen == []

    queue_store.mark_processed(["https://jobs.smartrecruiters.com/CERN/9001-summer"], db_path=str(paths["db"]))
    filtered_by_store = backfill.fetch_upstream_source(
        portals_subset["cern_careers"],
        seen_urls=set(),
        fetch_fn=fake_fetch,
        db_path=str(paths["db"]),
    )
    assert filtered_by_store == []

    # Coverage diff delta calculation
    before_report = {
        "total_opportunities": 10,
        "sources": [
            {"source_key": "fullyscholarships", "origin_type": "aggregator_portal", "total_items": 10, "unique_qualified_yield": 2},
            {"source_key": "inspirehep", "origin_type": "direct_funding_agency", "total_items": 0, "unique_qualified_yield": 0},
        ],
    }
    after_report = {
        "total_opportunities": 15,
        "sources": [
            {"source_key": "fullyscholarships", "origin_type": "aggregator_portal", "total_items": 10, "unique_qualified_yield": 2},
            {"source_key": "inspirehep", "origin_type": "direct_funding_agency", "total_items": 3, "unique_qualified_yield": 3},
            {"source_key": "cern_careers", "origin_type": "direct_funding_agency", "total_items": 2, "unique_qualified_yield": 2},
        ],
    }
    diff = backfill.compute_coverage_diff(before_report, after_report)
    assert diff["unique_qualified_delta"] == 5
    assert diff["upstream_direct_count_delta"] == 1
    assert diff["upstream_direct_items_delta"] == 5
    assert diff["net_covered_opportunities_delta"] == 5


# ---------------------------------------------------------------------------
# 4. src/sources/cli.py
# ---------------------------------------------------------------------------


def test_sources_cli_list_provenance_prune_and_backfill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    registry.save_portals(registry.load_portals(None), path=str(paths["portals"]))
    paths["seeds"].write_text("", encoding="utf-8")
    _seed_provenance_db(paths["db"])

    # 1. list --json
    rc_list = sources_cli.main(["list", "--portals", str(paths["portals"]), "--json"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(item["key"] == "fullyscholarships" and item["enabled"] is True for item in listed)

    # 2. provenance --json
    rc_prov = sources_cli.main([
        "provenance",
        "--db", str(paths["db"]),
        "--portals", str(paths["portals"]),
        "--seeds", str(paths["seeds"]),
        "--json",
    ])
    assert rc_prov == 0
    prov_out = json.loads(capsys.readouterr().out)
    assert prov_out["total_opportunities"] == 11
    assert "fullyscholarships" in prov_out["summary"]["candidate_disable_keys"]

    # 3. prune --apply --json
    rc_prune = sources_cli.main([
        "prune",
        "--db", str(paths["db"]),
        "--portals", str(paths["portals"]),
        "--apply",
        "--json",
    ])
    assert rc_prune == 0
    prune_out = json.loads(capsys.readouterr().out)
    assert prune_out["applied"] is True
    assert prune_out["disabled"] == ["fullyscholarships"]
    assert registry.load_portals(str(paths["portals"]))["fullyscholarships"]["enabled"] is False

    # 4. backfill --dry-run --json (mock network call)
    monkeypatch.setattr(
        backfill,
        "_call_fetch",
        lambda url, **kw: (
            url,
            json.dumps({
                "hits": {
                    "hits": [{
                        "id": "777",
                        "metadata": {
                            "control_number": 777,
                            "position": "CLI Dry-Run HEP Fellowship",
                            "deadline_date": "2099-08-01",
                        },
                    }]
                }
            }),
            200,
        ),
    )
    rc_back = sources_cli.main([
        "backfill",
        "--source", "inspirehep",
        "--db", str(paths["db"]),
        "--portals", str(paths["portals"]),
        "--dry-run",
        "--json",
    ])
    assert rc_back == 0
    back_out = json.loads(capsys.readouterr().out)
    assert back_out["sources_run"] == ["inspirehep"]
    assert back_out["fetched_total"] == 1
    assert back_out["observations_recorded"] == 0
    assert back_out["enqueued"]["enqueued"] == 0


# ---------------------------------------------------------------------------
# 5. portal_feeds.py & desktop/runner.py
# ---------------------------------------------------------------------------


def test_portal_feeds_skips_disabled_unless_include_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    queue_store.init_db(str(paths["db"]))

    portals_map = {
        "disabled_portal": {
            "key": "disabled_portal",
            "name": "Disabled Portal",
            "base_url": "https://disabled.example.com",
            "mode": "wp_rest",
            "origin_type": "aggregator_portal",
            "enabled": False,
        }
    }
    registry.save_portals(portals_map, path=str(paths["portals"]))

    called_urls: list[str] = []

    def fake_wp(portal: dict, pages: int, per_page: int, seen_urls: set[str], stats=None) -> list[dict]:
        called_urls.append(portal["key"])
        if stats is not None:
            stats["succeeded"] += 1
        return [
            {
                "source": portal["name"],
                "link": "https://disabled.example.com/award-1",
                "title": "Disabled Portal Physics Award",
                "official_link": "https://univ.example.edu/award-1",
                "extra_hashes": ["https://disabled.example.com/award-1"],
                "text": "Title: Disabled Portal Physics Award\n" + ("Fully funded MSc physics. " * 10),
                "scraped_date": "2026-12-01",
            }
        ]

    monkeypatch.setattr(portal_feeds, "harvest_wp_rest_portal", fake_wp)

    rc_skip = portal_feeds.run(["--portal", "disabled_portal", "--no-eval"])
    assert rc_skip == 0
    assert called_urls == []
    assert queue_store.load_backlog(str(paths["backlog"])) == []

    rc_inc = portal_feeds.run(["--portal", "disabled_portal", "--include-disabled", "--no-eval"])
    assert rc_inc == 0
    assert called_urls == ["disabled_portal"]
    assert len(queue_store.load_backlog(str(paths["backlog"]))) == 1


def test_portal_feeds_dispatches_upstream_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    queue_store.init_db(str(paths["db"]))

    portals_map = {
        "inspirehep": registry.DEFAULT_PORTALS["inspirehep"],
        "cern_careers": registry.DEFAULT_PORTALS["cern_careers"],
    }
    registry.save_portals(portals_map, path=str(paths["portals"]))

    dispatched: list[str] = []

    def fake_fetch_upstream(cfg: dict[str, Any], seen_urls=None, limit: int = 25, **kwargs) -> list[dict[str, Any]]:
        dispatched.append(cfg["mode"])
        if cfg["key"] == "inspirehep":
            return backfill.parse_inspirehep_records(
                {
                    "hits": {
                        "hits": [{
                            "id": "8801",
                            "metadata": {
                                "control_number": 8801,
                                "position": "INSPIRE Quantum Gravity Fellowship",
                                "institutions": [{"value": "Perimeter Institute"}],
                                "deadline_date": "2099-09-01",
                            },
                        }]
                    }
                },
                cfg=cfg,
            )
        return backfill.parse_smartrecruiters_records(
            {
                "content": [{
                    "id": "8802",
                    "name": "CERN Doctoral Student Fellowship",
                    "postingUrl": "https://jobs.smartrecruiters.com/CERN/8802-doc",
                    "applyUrl": "https://careers.cern/apply/8802",
                    "deadline": "2099-10-01",
                }]
            },
            cfg=cfg,
        )

    monkeypatch.setattr(portal_feeds.sources_backfill, "fetch_upstream_source", fake_fetch_upstream)

    rc = portal_feeds.run(["--portal", "inspirehep,cern_careers", "--pages", "1", "--per-page", "10", "--no-eval"])
    assert rc == 0
    assert dispatched == ["inspirehep_json", "smartrecruiters_json"]

    backlog = queue_store.load_backlog(str(paths["backlog"]))
    assert len(backlog) == 2

    conn = sqlite3.connect(str(paths["db"]))
    try:
        obs_keys = {r[0] for r in conn.execute("SELECT source_key FROM source_observations").fetchall()}
    finally:
        conn.close()
    assert obs_keys == {"inspirehep", "cern_careers"}


def test_desktop_runner_epic_b_tasks_and_validation() -> None:
    assert "source_provenance" in runner.TASKS
    assert "upstream_backfill" in runner.TASKS

    prov_task = runner.TASKS["source_provenance"]
    prov_defaults = runner.validate_args(prov_task, {})
    assert prov_defaults == {"output": "data/reports/source_provenance.md"}
    assert prov_task.argv(prov_defaults) == [
        "src/sources/cli.py",
        "provenance",
        "--output",
        "data/reports/source_provenance.md",
    ]
    prov_custom = runner.validate_args(prov_task, {"output": "data/reports/audit_custom.md"})
    assert prov_custom["output"] == "data/reports/audit_custom.md"

    backfill_task = runner.TASKS["upstream_backfill"]
    backfill_defaults = runner.validate_args(backfill_task, {})
    assert backfill_defaults == {"source": "all", "limit": "25"}
    assert backfill_task.argv(backfill_defaults) == [
        "src/sources/cli.py",
        "backfill",
        "--source",
        "all",
        "--limit",
        "25",
        "--enqueue",
    ]
    backfill_custom = runner.validate_args(
        backfill_task,
        {"source": "inspirehep,cern_careers", "limit": "15"},
    )
    assert backfill_custom == {"source": "inspirehep,cern_careers", "limit": "15"}

    with pytest.raises(ValueError):
        runner.validate_args(backfill_task, {"source": "bad slug!", "limit": "10"})
    with pytest.raises(ValueError):
        runner.validate_args(backfill_task, {"source": "all", "limit": "0"})
