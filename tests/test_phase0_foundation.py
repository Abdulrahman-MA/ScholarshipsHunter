"""Comprehensive offline Phase 0 foundation test suite (0.1, 0.2, E2, E3).

All tests are 100% offline, isolated via tmp_path / monkeypatch / HUNTER_TELEMETRY_FILE,
make zero live network calls, and never mutate real data/processed_history.db,
scholarships_tracker.xlsx, or repo data/telemetry/.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
from types import SimpleNamespace
from typing import Any
import urllib.request

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src import main as src_main  # noqa: E402
from src import telemetry  # noqa: E402
from src.analytics import build_marts  # noqa: E402
from src.cli import main as cli_main  # noqa: E402
from src.core import config as src_config  # noqa: E402
from src.core import exporter, matcher, queue_store  # noqa: E402
from src.core import store as core_store  # noqa: E402
from src.pipeline import evaluate, export, hydrate, ingest, persist  # noqa: E402
from src.store import export_excel, writer  # noqa: E402


def _patch_dual_module(
    monkeypatch: pytest.MonkeyPatch,
    primary: Any,
    alt_name: str,
    **attrs: Any,
) -> None:
    """Patch attributes on primary module and its short-name alias if loaded."""
    targets = [primary]
    alt = sys.modules.get(alt_name)
    if alt is not None and alt is not primary:
        targets.append(alt)
    for mod in targets:
        for key, val in attrs.items():
            monkeypatch.setattr(mod, key, val, raising=False)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Isolate config, SQLite DB, Excel tracker, lake, DLQ, and telemetry into tmp_path."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "processed_history.db"
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    tel_path = data_dir / "telemetry" / "runs.jsonl"
    dlq_path = data_dir / "dead_letter_queue.jsonl"
    backlog_path = data_dir / "scraped_backlog.json"
    seed_path = data_dir / "seed_links.txt"
    portals_path = data_dir / "portal_sources.json"
    lake_dir = data_dir / "lake"

    monkeypatch.setenv("HUNTER_TELEMETRY_FILE", str(tel_path))
    _patch_dual_module(
        monkeypatch,
        src_config,
        "core.config",
        BASE_DIR=str(tmp_path),
        DATA_DIR=str(data_dir),
        OUTPUT_EXCEL_FILE=str(excel_path),
        EXCEL_FILE=str(excel_path),
        PROCESSED_SQLITE_DB=str(db_path),
        DB_FILE=str(db_path),
        DLQ_FILE=str(dlq_path),
        BACKLOG_FILE=str(backlog_path),
        SEED_LINKS_FILE=str(seed_path),
        PORTAL_SOURCES_FILE=str(portals_path),
        GROQ_API_KEYS=[],
        GROQ_API_KEY="",
        GEMINI_API_KEYS=[],
        GEMINI_API_KEY="",
        USE_OLLAMA=False,
    )
    _patch_dual_module(
        monkeypatch,
        queue_store,
        "core.queue_store",
        DB_FILE=str(db_path),
        BACKLOG_FILE=str(backlog_path),
    )
    _patch_dual_module(
        monkeypatch,
        exporter,
        "core.exporter",
        DB_FILE=str(db_path),
        EXCEL_FILE=str(excel_path),
    )
    core_store.init_store(str(db_path))

    return {
        "root": tmp_path,
        "data_dir": data_dir,
        "db_path": db_path,
        "excel_path": excel_path,
        "telemetry_path": tel_path,
        "dlq_path": dlq_path,
        "backlog_path": backlog_path,
        "lake_dir": lake_dir,
    }


def _sample_extraction_dict(
    title: str = "CERN Theoretical Physics Fellowship",
    link: str = "https://careers.cern/fellowships/123",
    score: int = 88,
    deadline: str = "2099-12-31",
) -> dict[str, Any]:
    return {
        "match_score": score,
        "category": "Green" if score >= 75 else ("Yellow" if score >= 50 else "Red"),
        "opportunity_title": title,
        "opportunity_type": "Fellowship",
        "institution_or_country": "CERN, Switzerland",
        "deadline": deadline,
        "funding_status": "Fully Funded",
        "fields_of_study": ["Theoretical Physics", "HEP"],
        "application_link": link,
        "reasoning": "Strong alignment with theoretical and high-energy physics.",
        "action_items": "Prepare CV and research statement.",
    }


def _make_extraction(
    title: str = "CERN Theoretical Physics Fellowship",
    link: str = "https://careers.cern/fellowships/123",
    score: int = 88,
    deadline: str = "2099-12-31",
) -> matcher.OpportunityExtraction:
    return matcher.OpportunityExtraction(**_sample_extraction_dict(title, link, score, deadline))


# ---------------------------------------------------------------------------
# 1. Phase 0.1: Packaging, lockfile, and CI workflow invariants
# ---------------------------------------------------------------------------


def test_01_pyproject_toml_structure() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert pyproject_path.is_file()

    with open(pyproject_path, "rb") as fh:
        data = tomllib.load(fh)

    project = data["project"]
    assert project.get("requires-python")
    deps_raw = [str(d).lower() for d in project.get("dependencies", [])]
    assert any(d.startswith("duckdb") for d in deps_raw)
    assert any(d.startswith("pyarrow") for d in deps_raw)

    dev_deps = [str(d).lower() for d in data.get("dependency-groups", {}).get("dev", [])]
    assert any(d.startswith("pytest") for d in dev_deps)
    assert any(d.startswith("ruff") for d in dev_deps)

    tool = data.get("tool", {})
    assert tool.get("uv", {}).get("package") is False
    assert "lint" in tool.get("ruff", {})


def test_01_uv_lock_exists_and_not_gitignored() -> None:
    uv_lock = REPO_ROOT / "uv.lock"
    assert uv_lock.is_file()
    assert uv_lock.stat().st_size > 0
    with open(uv_lock, "rb") as fh:
        parsed = tomllib.load(fh)
    assert "package" in parsed

    gitignore_lines = [
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "!uv.lock" in gitignore_lines

    check = subprocess.run(
        ["git", "check-ignore", "uv.lock"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 1, f"uv.lock should not be ignored by git: {check.stdout} {check.stderr}"


def test_01_ci_workflow_commands() -> None:
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file()
    text = ci_path.read_text(encoding="utf-8")
    assert "uv sync --frozen" in text
    assert "ruff check ." in text
    assert "pytest" in text


# ---------------------------------------------------------------------------
# 2. Phase 0.2: Telemetry, LLM instrumentation, Excel IO, and baseline
# ---------------------------------------------------------------------------


def test_02_run_recorder_aggregates_and_load_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tel_file = tmp_path / "telemetry" / "runs.jsonl"
    monkeypatch.setenv("HUNTER_TELEMETRY_FILE", str(tel_file))

    with telemetry.RunRecorder("cli:test-run") as rec:
        telemetry.record_stage("ingest", duration_ms=120.5, status="ok", items_in=2, items_out=5)
        telemetry.record_stage("evaluate", duration_ms=250.25, status="partial", items_in=5, items_out=3)
        telemetry.record_llm_call(
            provider="groq",
            model="openai/gpt-oss-120b",
            duration_ms=80.0,
            ok=True,
            prompt_tokens=100,
            completion_tokens=40,
            total_tokens=140,
        )
        telemetry.record_llm_call(
            provider="gemini",
            model="gemini-2.5-flash",
            duration_ms=95.5,
            ok=False,
            prompt_tokens=50,
            completion_tokens=0,
            error="429 rate limit",
        )
        telemetry.record_excel_io(duration_ms=33.3, rows=12, ok=True, excel_path=str(tmp_path / "out.xlsx"))
        telemetry.record_source_yield(
            source="portal_feeds",
            duration_ms=42.0,
            exit_code=0,
            items_scraped=10,
            items_qualified=4,
        )
        rec.set_exit_code(0)

    # Append a blank line and a corrupt line to verify load_runs resilience
    with open(tel_file, "a", encoding="utf-8") as fh:
        fh.write("\n{corrupt json line\n")

    runs = telemetry.load_runs(tel_file)
    assert len(runs) == 1
    run = runs[0]
    assert run["command"] == "cli:test-run"
    assert run["exit_code"] == 0
    assert len(run["stages"]) == 2
    assert run["stages"][0]["stage"] == "ingest"
    assert run["stages"][1]["status"] == "partial"

    llm_summary = run["llm_summary"]
    assert llm_summary["calls"] == 2
    assert llm_summary["ok_calls"] == 1
    assert llm_summary["error_calls"] == 1
    assert llm_summary["prompt_tokens"] == 150
    assert llm_summary["completion_tokens"] == 40
    assert llm_summary["total_tokens"] == 190
    assert llm_summary["total_llm_ms"] == pytest.approx(175.5)
    assert set(llm_summary["by_provider"].keys()) == {"groq", "gemini"}
    assert llm_summary["by_provider"]["groq"]["ok_calls"] == 1
    assert llm_summary["by_provider"]["gemini"]["error_calls"] == 1

    assert run["excel_io"] == {"passes": 1, "ok_passes": 1, "total_ms": 33.3, "max_rows": 12}
    assert len(run["source_yield"]) == 1
    assert run["source_yield"][0]["source"] == "portal_feeds"
    assert run["source_yield"][0]["items_qualified"] == 4


@pytest.mark.parametrize("with_usage", [True, False])
def test_02_matcher_groq_records_telemetry_with_and_without_usage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_usage: bool,
) -> None:
    payload_json = json.dumps(_sample_extraction_dict())

    class FakeCompletions:
        def create(self, **_kwargs: Any) -> Any:
            msg = SimpleNamespace(content=payload_json)
            choice = SimpleNamespace(message=msg)
            if with_usage:
                usage = SimpleNamespace(prompt_tokens=111, completion_tokens=22, total_tokens=133)
                return SimpleNamespace(choices=[choice], usage=usage)
            return SimpleNamespace(choices=[choice])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(matcher, "Groq", lambda api_key: fake_client)
    monkeypatch.setattr(matcher.time, "sleep", lambda _s: None)

    tel_file = tmp_path / "groq_runs.jsonl"
    with telemetry.RunRecorder("test:groq", path=tel_file) as rec:
        opp, err = matcher.evaluate_with_groq("Physics PhD fellowship", api_key="fake-groq-key")

    assert err is None
    assert opp is not None
    assert opp.opportunity_title == "CERN Theoretical Physics Fellowship"

    summary = rec.to_dict()["llm_summary"]
    assert summary["calls"] == 1
    assert summary["ok_calls"] == 1
    assert rec.to_dict()["llm_calls"][0]["duration_ms"] >= 0.0
    if with_usage:
        assert summary["prompt_tokens"] == 111
        assert summary["completion_tokens"] == 22
        assert summary["total_tokens"] == 133
    else:
        assert summary["prompt_tokens"] == 0
        assert summary["completion_tokens"] == 0
        assert summary["total_tokens"] == 0


@pytest.mark.parametrize("with_usage", [True, False])
def test_02_matcher_gemini_records_telemetry_with_and_without_usage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_usage: bool,
) -> None:
    payload_json = json.dumps(_sample_extraction_dict(title="OIST Quantum Internship"))

    class FakeModels:
        def generate_content(self, **_kwargs: Any) -> Any:
            if with_usage:
                meta = SimpleNamespace(
                    prompt_token_count=200,
                    candidates_token_count=55,
                    total_token_count=255,
                )
                return SimpleNamespace(text=payload_json, usage_metadata=meta)
            return SimpleNamespace(text=payload_json)

    fake_client = SimpleNamespace(models=FakeModels())
    monkeypatch.setattr(matcher.genai, "Client", lambda api_key: fake_client)
    monkeypatch.setattr(matcher.time, "sleep", lambda _s: None)

    tel_file = tmp_path / "gemini_runs.jsonl"
    with telemetry.RunRecorder("test:gemini", path=tel_file) as rec:
        opp, err = matcher.evaluate_with_gemini("Quantum internship in Japan", api_key="fake-gemini-key")

    assert err is None
    assert opp is not None
    assert opp.opportunity_title == "OIST Quantum Internship"

    summary = rec.to_dict()["llm_summary"]
    assert summary["calls"] == 1
    assert summary["ok_calls"] == 1
    assert rec.to_dict()["llm_calls"][0]["provider"] == "gemini"
    assert rec.to_dict()["llm_calls"][0]["duration_ms"] >= 0.0
    if with_usage:
        assert summary["prompt_tokens"] == 200
        assert summary["completion_tokens"] == 55
        assert summary["total_tokens"] == 255
    else:
        assert summary["total_tokens"] == 0


@pytest.mark.parametrize("with_usage", [True, False])
def test_02_matcher_ollama_records_telemetry_with_and_without_usage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_usage: bool,
) -> None:
    body: dict[str, Any] = {
        "message": {"content": json.dumps(_sample_extraction_dict(title="DESY Summer Student"))}
    }
    if with_usage:
        body["prompt_eval_count"] = 85
        body["eval_count"] = 35
    encoded = json.dumps(body).encode("utf-8")

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def read(self) -> bytes:
            return encoded

    monkeypatch.setattr(urllib.request, "urlopen", lambda _req, timeout=40: FakeResponse())
    monkeypatch.setattr(matcher.time, "sleep", lambda _s: None)

    tel_file = tmp_path / "ollama_runs.jsonl"
    with telemetry.RunRecorder("test:ollama", path=tel_file) as rec:
        opp, err = matcher.evaluate_with_ollama("DESY summer program")

    assert err is None
    assert opp is not None
    assert opp.opportunity_title == "DESY Summer Student"

    summary = rec.to_dict()["llm_summary"]
    assert summary["calls"] == 1
    assert summary["ok_calls"] == 1
    assert rec.to_dict()["llm_calls"][0]["provider"] == "ollama"
    assert rec.to_dict()["llm_calls"][0]["duration_ms"] >= 0.0
    if with_usage:
        assert summary["prompt_tokens"] == 85
        assert summary["completion_tokens"] == 35
        assert summary["total_tokens"] == 120
    else:
        assert summary["total_tokens"] == 0


def test_02_export_excel_records_excel_io_timing(isolated_env: dict[str, Path]) -> None:
    db_path = str(isolated_env["db_path"])
    excel_path = str(isolated_env["excel_path"])
    writer.upsert_opportunities(
        [
            {
                "Category": "Green",
                "Title": "ICTP Postgraduate Diploma",
                "Type": "Pre-Master",
                "Deadline": "2099-10-01",
                "Funding": "Fully Funded",
                "Fields": "Theoretical Physics",
                "Link": "https://ictp.it/diploma",
                "Action Items": "Apply online",
                "Institution/Country": "ICTP, Italy",
                "Web Source": "PortalFeeds",
                "Match Score": 92,
                "AI Rationale": "Direct theoretical physics fit.",
                "Deep Checked": "Yes",
                "Status": "Active",
            }
        ],
        db_path=db_path,
        evaluation_model="test",
    )

    with telemetry.RunRecorder("test:export_excel", path=isolated_env["telemetry_path"]) as rec:
        ok = export_excel.export_projection(excel_path=excel_path, db_path=db_path)

    assert ok is True
    assert Path(excel_path).is_file()
    xl = rec.to_dict()["excel_io"]
    assert xl["passes"] == 1
    assert xl["ok_passes"] == 1
    assert xl["total_ms"] >= 0.0


def test_02_measure_live_baseline_and_write_report_without_repo_side_effects(
    isolated_env: dict[str, Path],
) -> None:
    repo_data_dir = REPO_ROOT / "data"
    before_entries = sorted(p.name for p in repo_data_dir.iterdir()) if repo_data_dir.exists() else []
    repo_tel_dir = repo_data_dir / "telemetry"
    before_tel = sorted(p.name for p in repo_tel_dir.iterdir()) if repo_tel_dir.exists() else []

    db_path = str(isolated_env["db_path"])
    tel_path = isolated_env["telemetry_path"]

    writer.upsert_opportunities(
        [
            {
                "Category": "Green",
                "Title": "CERN Fellowship",
                "Type": "Fellowship",
                "Deadline": "2099-11-15",
                "Funding": "Fully Funded",
                "Fields": "HEP",
                "Link": "https://cern.ch/fellowship-1",
                "Action Items": "Submit CV",
                "Institution/Country": "CERN",
                "Web Source": "PortalFeeds",
                "Match Score": 90,
                "AI Rationale": "Great fit",
                "Deep Checked": "Yes",
                "Status": "Active",
            },
            {
                "Category": "Yellow",
                "Title": "Archived Grant",
                "Type": "MSc",
                "Deadline": "2099-09-01",
                "Funding": "Fully Funded",
                "Fields": "Physics",
                "Link": "https://example.org/grant-2",
                "Action Items": "Done",
                "Institution/Country": "Germany",
                "Web Source": "OpportunityGenie",
                "Match Score": 65,
                "AI Rationale": "Archived item",
                "Deep Checked": "No",
                "Status": "Done",
                "archived": 1,
            },
        ],
        db_path=db_path,
        evaluation_model="test-model",
    )
    queue_store.enqueue_items(
        [{"text": "Pending physics MSc opportunity at ETH Zurich", "link": "https://ethz.ch/msc", "source": "PortalFeeds"}],
        db_path=db_path,
    )
    queue_store.mark_processed(["https://cern.ch/fellowship-1"], db_path=db_path)
    queue_store.mark_suppressed(["https://example.org/expired"], reason="expired", db_path=db_path)

    with telemetry.RunRecorder("cli:seed", path=tel_path):
        telemetry.record_llm_call("groq", "openai/gpt-oss-120b", 50.0, ok=True, prompt_tokens=20, completion_tokens=10)

    summary = telemetry.measure_live_baseline(
        db_path=db_path,
        telemetry_path=tel_path,
        include_lake=True,
        include_excel_projection=True,
    )
    assert summary["db_exists"] is True
    assert summary["total_opportunities"] == 2
    assert summary["active_opportunities"] == 1
    assert summary["archived_opportunities"] == 1
    assert summary["evaluations_count"] >= 2
    assert summary["processed_hashes_count"] >= 1
    assert summary["suppressed_hashes_count"] >= 1
    assert summary["queue_stats"].get("pending", 0) == 1
    assert summary["excel_projection_ok"] is True
    assert summary["lake_row_counts"]["opportunities"] == 2
    assert summary["logged_runs"] == 1
    assert summary["telemetry_summary"]["total_tokens"] == 30

    report_path = isolated_env["root"] / "baseline_report.md"
    written = telemetry.write_baseline_report(report_path, db_path=db_path, telemetry_path=tel_path)
    assert Path(written["output_path"]).is_file()
    md = report_path.read_text(encoding="utf-8")
    assert "# Baseline Telemetry & Performance Report" in md
    assert "## Store Counts" in md
    assert "## Measured I/O & Analytics Latencies" in md
    assert "## LLM Telemetry Summary" in md
    assert "## Per-Source Yield" in md

    after_entries = sorted(p.name for p in repo_data_dir.iterdir()) if repo_data_dir.exists() else []
    after_tel = sorted(p.name for p in repo_tel_dir.iterdir()) if repo_tel_dir.exists() else []
    assert after_entries == before_entries
    assert after_tel == before_tel


# ---------------------------------------------------------------------------
# 3. E2 / E3: Pipeline stages, CLI, src/main.py, and run_all.py
# ---------------------------------------------------------------------------


def test_e2_hydrate_message_short_and_long() -> None:
    short_msg = {
        "text": "Apply for the CERN Theoretical Physics Fellowship at https://aggregator.example/post-1",
        "link": "https://aggregator.example/post-1",
    }
    long_body = " ".join(["physics"] * 300)

    def fake_fetch(url: str, timeout: float = 20.0) -> tuple[str, str, int]:
        assert url == "https://aggregator.example/post-1"
        assert timeout == 20.0
        return "https://official.example.edu/fellowship", f"<html><body>{long_body}</body></html>", 200

    def fake_extract(_html: str, final_url: str) -> dict[str, Any]:
        return {
            "text": f"Official announcement from {final_url}: {long_body}",
            "official_links": ["https://apply.official.example.edu/portal"],
        }

    eval_text, hydrated = hydrate.hydrate_message(short_msg, fetch_fn=fake_fetch, extract_fn=fake_extract)
    assert "[Full Webpage Text from https://official.example.edu/fellowship]:" in eval_text
    assert hydrated["deep_checked"] == "Yes"
    assert hydrated["official_link"] == "https://apply.official.example.edu/portal"
    assert "https://official.example.edu/fellowship" in hydrated["extra_hashes"]

    # Long message (>=75 words) skips fetch cleanly and marks deep_checked = "Yes"
    long_msg = {"text": " ".join(["scholarship"] * 80), "link": "https://example.org/long"}

    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("fetch_fn should not be called for >=75 word messages")

    long_eval_text, long_updated = hydrate.hydrate_message(long_msg, fetch_fn=fail_if_called)
    assert long_eval_text == long_msg["text"]
    assert long_updated["deep_checked"] == "Yes"


def test_e2_e3_run_ingest_validation_success_and_failure_propagation(
    isolated_env: dict[str, Path],
) -> None:
    with pytest.raises(ValueError, match="Unknown ingest source"):
        ingest.run_ingest(sources=["not_a_real_source"])

    # Success when all selected mocked runners return 0
    async def ok_runner(name: str, _cmd: list[str]) -> tuple[str, int]:
        return (name, 0)

    with telemetry.RunRecorder("test:ingest_ok", path=isolated_env["telemetry_path"]) as rec_ok:
        res_ok = ingest.run_ingest(
            sources=["portal_feeds", "opportunitygenie"],
            recorder=rec_ok,
            runner_fn=ok_runner,
        )
    assert res_ok["exit_code"] == 0
    assert len(res_ok["passed"]) == 2
    assert len(res_ok["failed"]) == 0
    d_ok = rec_ok.to_dict()
    assert d_ok["stages"][0]["stage"] == "ingest"
    assert d_ok["stages"][0]["status"] == "ok"
    assert [y["source"] for y in d_ok["source_yield"]] == ["portal_feeds", "opportunitygenie"]

    # E3: Propagates exit_code == 1 when ANY source returns non-zero
    async def partial_fail_runner(name: str, _cmd: list[str]) -> tuple[str, int]:
        return (name, 1 if name == "OpportunityGenie" else 0)

    with telemetry.RunRecorder("test:ingest_fail", path=isolated_env["telemetry_path"]) as rec_fail:
        res_fail = ingest.run_ingest(
            sources=["portal_feeds", "opportunitygenie"],
            recorder=rec_fail,
            runner_fn=partial_fail_runner,
        )
    assert res_fail["exit_code"] == 1
    assert len(res_fail["passed"]) == 1
    assert len(res_fail["failed"]) == 1
    d_fail = rec_fail.to_dict()
    assert d_fail["stages"][0]["status"] == "error"
    yields_by_src = {y["source"]: y["exit_code"] for y in d_fail["source_yield"]}
    assert yields_by_src == {"portal_feeds": 0, "opportunitygenie": 1}


def test_e2_evaluate_backlog_and_persist_flush_dlq_and_transient(
    isolated_env: dict[str, Path],
) -> None:
    db_path = str(isolated_env["db_path"])
    backlog_path = str(isolated_env["backlog_path"])
    dlq_path = isolated_env["dlq_path"]
    excel_path = isolated_env["excel_path"]

    long_prefix = " ".join(["Fully funded computational physics opportunity"] * 20)
    items = [
        {
            "text": f"{long_prefix} Valid Item One for theoretical physics fellowship.",
            "link": "https://example.edu/valid-1",
            "source": "PortalFeeds",
            "deadline": "2099-12-31",
        },
        {
            "text": f"{long_prefix} Malformed Item Two triggers permanent validation error.",
            "link": "https://example.edu/malformed-2",
            "source": "PortalFeeds",
            "deadline": "2099-12-31",
        },
        {
            "text": f"{long_prefix} Transient Item Three hits rate limit.",
            "link": "https://example.edu/transient-3",
            "source": "PortalFeeds",
            "deadline": "2099-12-31",
        },
        {
            "text": f"{long_prefix} Remaining Item Four stays preserved in backlog.",
            "link": "https://example.edu/remaining-4",
            "source": "PortalFeeds",
            "deadline": "2099-12-31",
        },
    ]
    queue_store.save_backlog(items, backlog_path=backlog_path, db_path=db_path)

    def fake_evaluate(eval_text: str) -> tuple[Any, str | None]:
        if "Valid Item One" in eval_text:
            return _make_extraction(title="Valid Physics Fellowship", link="https://example.edu/valid-1"), None
        if "Malformed Item Two" in eval_text:
            return None, "Schema validation failed: missing funding_status"
        return None, "429 rate limit exceeded"

    with telemetry.RunRecorder("test:evaluate", path=isolated_env["telemetry_path"]) as rec:
        result = evaluate.evaluate_backlog(
            limit=0,
            sleep_s=0.0,
            flush_size=5,
            evaluate_fn=fake_evaluate,
            sleep_fn=lambda _s: None,
            fetch_fn=lambda *_a, **_kw: ("", "", 404),
            cfg=src_config,
            qs_mod=queue_store,
            exp_mod=exporter,
            recorder=rec,
        )

    assert result["exit_code"] == 0
    assert result["evaluated"] == 1
    assert result["flushed"] == 1
    assert result["dlq"] == 1
    assert result["transient_stop"] is True

    # Valid item persisted to Excel + SQLite and marked processed
    assert excel_path.is_file()
    assert queue_store.is_processed_or_suppressed(["https://example.edu/valid-1"], db_path=db_path)

    # Malformed item quarantined to DLQ and removed from backlog
    assert dlq_path.is_file()
    dlq_lines = [json.loads(line) for line in dlq_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(dlq_lines) == 1
    assert dlq_lines[0]["link"] == "https://example.edu/malformed-2"

    # Transient + remaining items preserved in backlog
    remaining = queue_store.load_backlog(backlog_path=backlog_path, db_path=db_path)
    remaining_links = {item["link"] for item in remaining}
    assert "https://example.edu/transient-3" in remaining_links
    assert "https://example.edu/remaining-4" in remaining_links
    assert "https://example.edu/valid-1" not in remaining_links
    assert "https://example.edu/malformed-2" not in remaining_links

    # Direct flush_evaluated_batch tests: failure keeps items, success clears & acks
    batch = [
        {
            "opp": _make_extraction(title="Direct Flush Opp", link="https://example.edu/direct-5"),
            "msg": {"text": "Direct flush test item", "link": "https://example.edu/direct-5"},
        }
    ]
    fail_exp = SimpleNamespace(export_to_excel=lambda *_a, **_kw: False)
    assert persist.flush_evaluated_batch(batch, excel_path=str(excel_path), cfg=src_config, exp_mod=fail_exp, qs_mod=queue_store) is False
    assert len(batch) == 1

    assert persist.flush_evaluated_batch(batch, excel_path=str(excel_path), cfg=src_config, exp_mod=exporter, qs_mod=queue_store, recorder=rec) is True
    assert batch == []
    assert queue_store.is_processed_or_suppressed(["https://example.edu/direct-5"], db_path=db_path)


def test_e2_run_export_excel_and_parquet_lake(isolated_env: dict[str, Path]) -> None:
    db_path = str(isolated_env["db_path"])
    excel_path = isolated_env["excel_path"]
    lake_dir = isolated_env["lake_dir"]

    writer.upsert_opportunities(
        [
            {
                "Category": "Green",
                "Title": "DESY Fellowship",
                "Type": "Fellowship",
                "Deadline": "2099-08-15",
                "Funding": "Fully Funded",
                "Fields": "Computational Physics",
                "Link": "https://desy.de/fellowship",
                "Action Items": "Apply",
                "Institution/Country": "DESY, Germany",
                "Web Source": "PortalFeeds",
                "Match Score": 85,
                "AI Rationale": "Strong match",
                "Deep Checked": "Yes",
                "Status": "Active",
            }
        ],
        db_path=db_path,
        evaluation_model="test",
    )

    with telemetry.RunRecorder("test:export", path=isolated_env["telemetry_path"]) as rec:
        res = export.run_export(
            excel_path=str(excel_path),
            db_path=db_path,
            build_lake=True,
            lake_dir=str(lake_dir),
            recorder=rec,
        )

    assert res["exit_code"] == 0
    assert res["projected"] is True
    assert excel_path.is_file()
    assert res["lake_counts"] is not None
    assert res["lake_counts"]["opportunities"] == 1
    for tbl in build_marts.ANALYTICAL_TABLES:
        assert (lake_dir / f"{tbl}.parquet").is_file()

    rec_dict = rec.to_dict()
    assert rec_dict["stages"][0]["stage"] == "export"
    assert rec_dict["stages"][0]["status"] == "ok"
    assert rec_dict["excel_io"]["passes"] == 1


def test_e2_e3_cli_main_subcommands(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = str(isolated_env["db_path"])
    excel_path = str(isolated_env["excel_path"])
    lake_dir = str(isolated_env["lake_dir"])
    tel_path = isolated_env["telemetry_path"]

    writer.upsert_opportunities(
        [
            {
                "Category": "Green",
                "Title": "Perimeter Scholars International",
                "Type": "MSc",
                "Deadline": "2099-12-01",
                "Funding": "Fully Funded",
                "Fields": "Theoretical Physics",
                "Link": "https://perimeterinstitute.ca/psi",
                "Action Items": "Submit application",
                "Institution/Country": "Perimeter Institute, Canada",
                "Web Source": "PortalFeeds",
                "Match Score": 95,
                "AI Rationale": "Top theoretical physics MSc.",
                "Deep Checked": "Yes",
                "Status": "Active",
            }
        ],
        db_path=db_path,
        evaluation_model="test",
    )

    # 1. ingest (success & unknown-source error)
    monkeypatch.setattr(
        ingest,
        "run_ingest",
        lambda sources=None, timeout_s=None, recorder=None, **_kw: {
            "exit_code": 0,
            "results": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 0, "duration_ms": 1.0}],
            "passed": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 0}],
            "failed": [],
        },
    )
    assert cli_main(["ingest", "--sources", "portal_feeds"]) == 0

    # 2. evaluate
    monkeypatch.setattr(
        evaluate,
        "evaluate_backlog",
        lambda limit=0, sleep_s=2.0, recorder=None, **_kw: {"exit_code": 0, "evaluated": 0},
    )
    assert cli_main(["evaluate", "--limit", "1", "--sleep", "0"]) == 0

    # 3. export (real Excel + Parquet lake into tmp_path)
    assert cli_main(["export", "--output", excel_path, "--db", db_path, "--lake", "--lake-dir", lake_dir]) == 0
    assert Path(excel_path).is_file()
    assert (Path(lake_dir) / "opportunities.parquet").is_file()

    # 4. run-all propagating non-zero exit code when ingest fails
    monkeypatch.setattr(
        ingest,
        "run_ingest",
        lambda sources=None, timeout_s=None, recorder=None, **_kw: {
            "exit_code": 1,
            "results": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 1, "duration_ms": 1.0}],
            "passed": [],
            "failed": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 1}],
        },
    )
    assert cli_main(["run-all", "--sources", "portal_feeds", "--skip-eval"]) == 1

    # 5. clean (--auto, isolated tmp_path Excel & DB)
    assert cli_main(["clean", "--auto", "--excel", excel_path]) == 0

    # 6. analytics --json
    capsys.readouterr()
    assert cli_main(["analytics", "funnel", "--lake-dir", lake_dir, "--json"]) == 0
    analytics_out = json.loads(capsys.readouterr().out)
    assert isinstance(analytics_out, list)
    assert len(analytics_out) == 1
    assert analytics_out[0]["source"] == "PortalFeeds"

    # 7. sources list --json
    portals_json = isolated_env["data_dir"] / "portal_sources.json"
    portals_json.write_text("{}", encoding="utf-8")
    capsys.readouterr()
    assert cli_main(["sources", "list", "--portals", str(portals_json), "--json"]) == 0
    sources_out = json.loads(capsys.readouterr().out)
    assert isinstance(sources_out, list)
    assert len(sources_out) > 0

    # 8. baseline --json
    capsys.readouterr()
    assert cli_main(["baseline", "--db", db_path, "--telemetry", str(tel_path), "--json"]) == 0
    baseline_out = json.loads(capsys.readouterr().out)
    assert baseline_out["total_opportunities"] == 1
    assert baseline_out["db_path"] == os.path.abspath(db_path)

    logged_commands = [r["command"] for r in telemetry.load_runs(tel_path)]
    assert "cli:ingest" in logged_commands
    assert "cli:evaluate" in logged_commands
    assert "cli:export" in logged_commands
    assert "cli:run-all" in logged_commands
    assert "cli:clean" in logged_commands
    assert "cli:analytics" in logged_commands
    assert "cli:sources" in logged_commands
    assert "cli:baseline" in logged_commands


def test_e3_src_main_and_run_all_compatibility_propagate_failures(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verify src.main.main propagates exit_code=1 from evaluate_backlog
    monkeypatch.setattr(src_main, "evaluate_backlog", lambda **_kw: {"exit_code": 1})
    monkeypatch.setattr(sys, "argv", ["src/main.py", "--mode", "backlog", "--limit", "1"])
    assert src_main.main() == 1

    # Verify root run_all.main() propagates exit_code=1 when run_ingest reports failure
    import run_all

    _patch_dual_module(
        monkeypatch,
        queue_store,
        "core.queue_store",
        load_backlog=lambda *_a, **_kw: [],
    )
    monkeypatch.setattr(
        run_all,
        "run_ingest",
        lambda timeout_s=900, recorder=None: {
            "exit_code": 1,
            "results": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 1}],
            "passed": [],
            "failed": [{"source": "portal_feeds", "name": "PortalFeeds", "rc": 1}],
        },
    )
    assert asyncio.run(run_all.main()) == 1

    runs = telemetry.load_runs(isolated_env["telemetry_path"])
    assert any(r["command"] == "run_all" and r["exit_code"] == 1 for r in runs)
