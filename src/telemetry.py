"""Baseline JSONL telemetry recorder and non-destructive live baseline measurement."""

from __future__ import annotations

import contextvars
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any
import uuid

try:
    from src.core import config
except ImportError:  # pragma: no cover - fallback when src/ is on sys.path directly
    from core import config  # type: ignore[no-redef]


_ACTIVE_RECORDER: contextvars.ContextVar[RunRecorder | None] = contextvars.ContextVar(
    "hunter_active_run_recorder",
    default=None,
)
_WRITE_LOCK = threading.Lock()


def resolve_telemetry_path(path: str | Path | None = None) -> Path:
    """Resolve telemetry JSONL path (explicit > HUNTER_TELEMETRY_FILE > default)."""
    if path is not None and str(path).strip():
        return Path(path)
    env_path = os.environ.get("HUNTER_TELEMETRY_FILE", "").strip()
    if env_path:
        return Path(env_path)
    return Path(config.BASE_DIR) / "data" / "telemetry" / "runs.jsonl"


def current_recorder() -> RunRecorder | None:
    """Return the active context-local RunRecorder, if any."""
    return _ACTIVE_RECORDER.get()


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _safe_nonneg_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(float(value.strip())))
        except ValueError:
            return 0
    return 0


class RunRecorder:
    """Thread-safe, context-local JSONL telemetry collector for a single pipeline run."""

    def __init__(
        self,
        command: str,
        path: str | Path | None = None,
        enabled: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.run_id: str = uuid.uuid4().hex[:16]
        self.command: str = str(command)
        self._configured_path: str | Path | None = path
        self.path: Path = resolve_telemetry_path(path)
        self.enabled: bool = bool(enabled)
        self.metadata: dict[str, Any] = dict(metadata) if metadata else {}

        self._lock = threading.Lock()
        self._token: contextvars.Token[RunRecorder | None] | None = None
        self._start_perf: float | None = None
        self.started_at: str = ""
        self.finished_at: str = ""
        self.duration_ms: float = 0.0
        self.exit_code: int | None = None

        self._stages: list[dict[str, Any]] = []
        self._llm_calls: list[dict[str, Any]] = []
        self._excel_io: list[dict[str, Any]] = []
        self._source_yield: list[dict[str, Any]] = []

    def __enter__(self) -> RunRecorder:
        self._start_perf = time.perf_counter()
        self.started_at = _utc_now_iso()
        self._token = _ACTIVE_RECORDER.set(self)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        try:
            with self._lock:
                self.finished_at = _utc_now_iso()
                if self._start_perf is not None:
                    self.duration_ms = round((time.perf_counter() - self._start_perf) * 1000.0, 2)
                if exc_type is not None:
                    if self.exit_code is None:
                        self.exit_code = 1
                    self.metadata.setdefault("exception", f"{exc_type.__name__}: {exc_val}")
                elif self.exit_code is None:
                    self.exit_code = 0
        finally:
            if self._token is not None:
                _ACTIVE_RECORDER.reset(self._token)
                self._token = None

        if self.enabled:
            self.flush()
        return False

    def set_exit_code(self, code: int) -> None:
        with self._lock:
            self.exit_code = int(code)

    def record_stage(
        self,
        stage: str,
        duration_ms: float,
        status: str = "ok",
        items_in: int = 0,
        items_out: int = 0,
        error: str = "",
    ) -> None:
        entry = {
            "stage": str(stage),
            "duration_ms": round(max(0.0, float(duration_ms)), 2),
            "status": str(status),
            "items_in": int(items_in),
            "items_out": int(items_out),
            "error": str(error or ""),
        }
        with self._lock:
            self._stages.append(entry)

    def record_llm_call(
        self,
        provider: str,
        model: str,
        duration_ms: float,
        ok: bool = True,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        error: str = "",
    ) -> None:
        p_tok = _safe_nonneg_int(prompt_tokens)
        c_tok = _safe_nonneg_int(completion_tokens)
        t_tok = _safe_nonneg_int(total_tokens) or (p_tok + c_tok)
        entry = {
            "provider": str(provider),
            "model": str(model),
            "duration_ms": round(max(0.0, float(duration_ms)), 2),
            "ok": bool(ok),
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "total_tokens": t_tok,
            "error": str(error or ""),
        }
        with self._lock:
            self._llm_calls.append(entry)

    def record_excel_io(
        self,
        duration_ms: float,
        rows: int = 0,
        ok: bool = True,
        excel_path: str = "",
    ) -> None:
        entry = {
            "duration_ms": round(max(0.0, float(duration_ms)), 2),
            "rows": max(0, int(rows)),
            "ok": bool(ok),
            "excel_path": str(excel_path or ""),
        }
        with self._lock:
            self._excel_io.append(entry)

    def record_source_yield(
        self,
        source: str,
        duration_ms: float = 0.0,
        exit_code: int = 0,
        items_scraped: int = 0,
        items_qualified: int = 0,
    ) -> None:
        entry = {
            "source": str(source),
            "duration_ms": round(max(0.0, float(duration_ms)), 2),
            "exit_code": int(exit_code),
            "items_scraped": max(0, int(items_scraped)),
            "items_qualified": max(0, int(items_qualified)),
        }
        with self._lock:
            self._source_yield.append(entry)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            stages = [dict(s) for s in self._stages]
            llm_calls = [dict(c) for c in self._llm_calls]
            excel_events = [dict(e) for e in self._excel_io]
            source_yield = [dict(y) for y in self._source_yield]
            metadata = dict(self.metadata)
            started_at = self.started_at or _utc_now_iso()
            finished_at = self.finished_at or _utc_now_iso()
            if self.finished_at:
                duration_ms = self.duration_ms
            elif self._start_perf is not None:
                duration_ms = round((time.perf_counter() - self._start_perf) * 1000.0, 2)
            else:
                duration_ms = 0.0
            exit_code = 0 if self.exit_code is None else self.exit_code

        by_provider: dict[str, dict[str, Any]] = {}
        ok_calls = 0
        error_calls = 0
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        total_llm_ms = 0.0

        for call in llm_calls:
            prov = call["provider"]
            bucket = by_provider.setdefault(
                prov,
                {
                    "calls": 0,
                    "ok_calls": 0,
                    "error_calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "total_llm_ms": 0.0,
                },
            )
            bucket["calls"] += 1
            if call["ok"]:
                ok_calls += 1
                bucket["ok_calls"] += 1
            else:
                error_calls += 1
                bucket["error_calls"] += 1

            prompt_tokens += call["prompt_tokens"]
            completion_tokens += call["completion_tokens"]
            total_tokens += call["total_tokens"]
            total_llm_ms += call["duration_ms"]

            bucket["prompt_tokens"] += call["prompt_tokens"]
            bucket["completion_tokens"] += call["completion_tokens"]
            bucket["total_tokens"] += call["total_tokens"]
            bucket["total_llm_ms"] = round(bucket["total_llm_ms"] + call["duration_ms"], 2)

        llm_summary = {
            "calls": len(llm_calls),
            "ok_calls": ok_calls,
            "error_calls": error_calls,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "total_llm_ms": round(total_llm_ms, 2),
            "by_provider": by_provider,
        }

        excel_summary = {
            "passes": len(excel_events),
            "ok_passes": sum(1 for e in excel_events if e["ok"]),
            "total_ms": round(sum(e["duration_ms"] for e in excel_events), 2),
            "max_rows": max((e["rows"] for e in excel_events), default=0),
        }

        return {
            "run_id": self.run_id,
            "command": self.command,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "exit_code": exit_code,
            "metadata": metadata,
            "stages": stages,
            "llm_summary": llm_summary,
            "llm_calls": llm_calls,
            "excel_io": excel_summary,
            "source_yield": source_yield,
        }

    def flush(self, path: str | Path | None = None) -> Path | None:
        if not self.enabled:
            return None
        target = resolve_telemetry_path(path if path is not None else self._configured_path)
        payload = json.dumps(self.to_dict(), ensure_ascii=False)
        with _WRITE_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(payload + "\n")
                fh.flush()
        self.path = target
        return target


def record_stage(
    stage: str,
    duration_ms: float,
    status: str = "ok",
    items_in: int = 0,
    items_out: int = 0,
    error: str = "",
    recorder: RunRecorder | None = None,
) -> None:
    target = recorder if recorder is not None else current_recorder()
    if target is not None:
        target.record_stage(
            stage=stage,
            duration_ms=duration_ms,
            status=status,
            items_in=items_in,
            items_out=items_out,
            error=error,
        )


def record_llm_call(
    provider: str,
    model: str,
    duration_ms: float,
    ok: bool = True,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    error: str = "",
    recorder: RunRecorder | None = None,
) -> None:
    target = recorder if recorder is not None else current_recorder()
    if target is not None:
        target.record_llm_call(
            provider=provider,
            model=model,
            duration_ms=duration_ms,
            ok=ok,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            error=error,
        )


def record_excel_io(
    duration_ms: float,
    rows: int = 0,
    ok: bool = True,
    excel_path: str = "",
    recorder: RunRecorder | None = None,
) -> None:
    target = recorder if recorder is not None else current_recorder()
    if target is not None:
        target.record_excel_io(
            duration_ms=duration_ms,
            rows=rows,
            ok=ok,
            excel_path=excel_path,
        )


def record_source_yield(
    source: str,
    duration_ms: float = 0.0,
    exit_code: int = 0,
    items_scraped: int = 0,
    items_qualified: int = 0,
    recorder: RunRecorder | None = None,
) -> None:
    target = recorder if recorder is not None else current_recorder()
    if target is not None:
        target.record_source_yield(
            source=source,
            duration_ms=duration_ms,
            exit_code=exit_code,
            items_scraped=items_scraped,
            items_qualified=items_qualified,
        )


def load_runs(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read telemetry JSONL records safely, skipping missing files or blank lines."""
    target = resolve_telemetry_path(path)
    if not target.exists():
        return []

    runs: list[dict[str, Any]] = []
    with open(target, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                runs.append(parsed)
    return runs


def measure_live_baseline(
    db_path: str | None = None,
    telemetry_path: str | Path | None = None,
    include_lake: bool = True,
    include_excel_projection: bool = True,
) -> dict[str, Any]:
    """Measure non-destructive baseline store counts, IO timings, and telemetry totals."""
    try:
        from src.analytics import build_marts, duck
        from src.core import store as core_store
    except ImportError:  # pragma: no cover - fallback when src/ is on sys.path directly
        from analytics import build_marts, duck  # type: ignore[no-redef]
        from core import store as core_store  # type: ignore[no-redef]

    resolved_db = core_store.get_db_path(db_path)
    resolved_telemetry = resolve_telemetry_path(telemetry_path)
    db_exists = resolved_db == ":memory:" or os.path.exists(resolved_db)

    sqlite_read_ms = 0.0
    total_opportunities = 0
    active_opportunities = 0
    archived_opportunities = 0
    evaluations_count = 0
    processed_hashes_count = 0
    suppressed_hashes_count = 0
    queue_stats: dict[str, int] = {}
    source_yield: list[dict[str, Any]] = []

    excel_projection_ms = 0.0
    excel_projection_ok = False
    excel_size_bytes = 0

    parquet_build_ms = 0.0
    duckdb_funnel_ms = 0.0
    lake_row_counts: dict[str, int] = {}

    if db_exists:
        t0 = time.perf_counter()
        if resolved_db == ":memory:":
            conn = sqlite3.connect(":memory:", timeout=30.0)
        else:
            db_uri = f"{Path(resolved_db).resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(db_uri, uri=True, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON;")
        conn.execute("PRAGMA busy_timeout=30000;")
        try:
            existing_tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "opportunities" in existing_tables:
                opp_row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_opportunities,
                        SUM(CASE WHEN COALESCE(archived, 0) = 0 THEN 1 ELSE 0 END) AS active_opportunities,
                        SUM(CASE WHEN COALESCE(archived, 0) = 1 THEN 1 ELSE 0 END) AS archived_opportunities
                    FROM opportunities
                    """
                ).fetchone()
                if opp_row is not None:
                    total_opportunities = int(opp_row["total_opportunities"] or 0)
                    active_opportunities = int(opp_row["active_opportunities"] or 0)
                    archived_opportunities = int(opp_row["archived_opportunities"] or 0)

            if "evaluations" in existing_tables:
                evaluations_count = int(
                    conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
                )
            if "processed_hashes" in existing_tables:
                processed_hashes_count = int(
                    conn.execute("SELECT COUNT(*) FROM processed_hashes").fetchone()[0]
                )
            if "suppressed_hashes" in existing_tables:
                suppressed_hashes_count = int(
                    conn.execute("SELECT COUNT(*) FROM suppressed_hashes").fetchone()[0]
                )

            if "ingest_queue" in existing_tables:
                for q_row in conn.execute(
                    """
                    SELECT
                        COALESCE(NULLIF(TRIM(status), ''), 'unknown') AS status,
                        COUNT(*) AS cnt
                    FROM ingest_queue
                    GROUP BY 1
                    ORDER BY 1 ASC
                    """
                ).fetchall():
                    queue_stats[str(q_row["status"])] = int(q_row["cnt"])

            if "opportunities" in existing_tables:
                for s_row in conn.execute(
                    """
                    SELECT
                        COALESCE(NULLIF(TRIM(web_source), ''), 'Unknown') AS source,
                        COUNT(*) AS total_items,
                        SUM(CASE WHEN match_score IS NOT NULL AND match_score >= 70 THEN 1 ELSE 0 END) AS qualified_items,
                        ROUND(AVG(CAST(match_score AS REAL)), 2) AS avg_score
                    FROM opportunities
                    GROUP BY 1
                    ORDER BY total_items DESC, qualified_items DESC, source ASC
                    """
                ).fetchall():
                    avg_val = s_row["avg_score"]
                    source_yield.append(
                        {
                            "source": str(s_row["source"]),
                            "total_items": int(s_row["total_items"] or 0),
                            "qualified_items": int(s_row["qualified_items"] or 0),
                            "avg_score": round(float(avg_val), 2) if avg_val is not None else None,
                        }
                    )
        finally:
            conn.close()
        sqlite_read_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if include_excel_projection:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_xlsx = os.path.join(tmpdir, "baseline_projection.xlsx")
                t_xl = time.perf_counter()
                try:
                    excel_projection_ok = bool(
                        core_store.project_to_excel(excel_path=tmp_xlsx, db_path=resolved_db)
                    )
                except Exception:
                    excel_projection_ok = False
                excel_projection_ms = round((time.perf_counter() - t_xl) * 1000.0, 2)
                if excel_projection_ok and os.path.exists(tmp_xlsx):
                    excel_size_bytes = os.path.getsize(tmp_xlsx)

        if include_lake:
            with tempfile.TemporaryDirectory() as tmpdir:
                t_pq = time.perf_counter()
                lake_row_counts = build_marts.export_parquet_lake(
                    db_path=resolved_db,
                    lake_dir=tmpdir,
                )
                parquet_build_ms = round((time.perf_counter() - t_pq) * 1000.0, 2)

                t_duck = time.perf_counter()
                duck.mart_source_funnel(lake_dir=tmpdir)
                duckdb_funnel_ms = round((time.perf_counter() - t_duck) * 1000.0, 2)

    runs = load_runs(resolved_telemetry)
    logged_llm_calls = 0
    logged_llm_ok_calls = 0
    logged_llm_error_calls = 0
    logged_prompt_tokens = 0
    logged_completion_tokens = 0
    logged_total_tokens = 0
    logged_total_llm_ms = 0.0
    commands: dict[str, int] = {}

    for run in runs:
        cmd = str(run.get("command") or "unknown")
        commands[cmd] = commands.get(cmd, 0) + 1
        llm = run.get("llm_summary") or {}
        logged_llm_calls += int(llm.get("calls") or 0)
        logged_llm_ok_calls += int(llm.get("ok_calls") or 0)
        logged_llm_error_calls += int(llm.get("error_calls") or 0)
        logged_prompt_tokens += int(llm.get("prompt_tokens") or 0)
        logged_completion_tokens += int(llm.get("completion_tokens") or 0)
        logged_total_tokens += int(llm.get("total_tokens") or 0)
        logged_total_llm_ms += float(llm.get("total_llm_ms") or 0.0)

    return {
        "generated_at": _utc_now_iso(),
        "db_path": os.path.abspath(resolved_db) if resolved_db != ":memory:" else ":memory:",
        "db_exists": db_exists,
        "telemetry_path": str(resolved_telemetry),
        "sqlite_read_ms": sqlite_read_ms,
        "total_opportunities": total_opportunities,
        "active_opportunities": active_opportunities,
        "archived_opportunities": archived_opportunities,
        "evaluations_count": evaluations_count,
        "processed_hashes_count": processed_hashes_count,
        "suppressed_hashes_count": suppressed_hashes_count,
        "queue_stats": queue_stats,
        "excel_projection_ms": excel_projection_ms,
        "excel_projection_ok": excel_projection_ok,
        "excel_size_bytes": excel_size_bytes,
        "parquet_build_ms": parquet_build_ms,
        "duckdb_funnel_ms": duckdb_funnel_ms,
        "lake_row_counts": lake_row_counts,
        "source_yield": source_yield,
        "logged_runs": len(runs),
        "telemetry_summary": {
            "logged_runs": len(runs),
            "llm_calls": logged_llm_calls,
            "llm_ok_calls": logged_llm_ok_calls,
            "llm_error_calls": logged_llm_error_calls,
            "prompt_tokens": logged_prompt_tokens,
            "completion_tokens": logged_completion_tokens,
            "total_tokens": logged_total_tokens,
            "total_llm_ms": round(logged_total_llm_ms, 2),
            "commands": commands,
        },
    }


def _md_cell(val: Any) -> str:
    return str(val if val is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def render_baseline_markdown(summary: dict[str, Any]) -> str:
    """Render an aggregate-only baseline Markdown report without personal PII."""
    queue_stats = summary.get("queue_stats") or {}
    lake_counts = summary.get("lake_row_counts") or {}
    tel = summary.get("telemetry_summary") or {}
    sources = summary.get("source_yield") or []

    queue_text = (
        ", ".join(f"`{k}`={v}" for k, v in sorted(queue_stats.items()))
        if queue_stats
        else "empty"
    )
    lake_text = (
        ", ".join(f"`{k}`={v}" for k, v in lake_counts.items())
        if lake_counts
        else "not built"
    )

    lines: list[str] = [
        "# Baseline Telemetry & Performance Report",
        "",
        f"- **Generated (UTC):** `{summary.get('generated_at', '')}`",
        f"- **Canonical DB Present:** `{bool(summary.get('db_exists', False))}`",
        f"- **Logged Telemetry Runs:** `{summary.get('logged_runs', 0)}`",
        "",
        "## Store Counts",
        "",
        f"- **Total Opportunities:** `{summary.get('total_opportunities', 0)}`",
        f"- **Active Opportunities:** `{summary.get('active_opportunities', 0)}`",
        f"- **Archived Opportunities:** `{summary.get('archived_opportunities', 0)}`",
        f"- **Evaluations:** `{summary.get('evaluations_count', 0)}`",
        f"- **Processed Hashes:** `{summary.get('processed_hashes_count', 0)}`",
        f"- **Suppressed Hashes:** `{summary.get('suppressed_hashes_count', 0)}`",
        f"- **Ingest Queue:** {queue_text}",
        "",
        "## Measured I/O & Analytics Latencies",
        "",
        "| Operation | Latency (ms) | Status / Output |",
        "| --- | ---: | --- |",
        f"| SQLite read & migration check | {float(summary.get('sqlite_read_ms') or 0.0):.2f} | ok={bool(summary.get('db_exists', False))} |",
        f"| Temporary Excel projection | {float(summary.get('excel_projection_ms') or 0.0):.2f} | ok={bool(summary.get('excel_projection_ok', False))}, bytes={int(summary.get('excel_size_bytes') or 0)} |",
        f"| Temporary Parquet lake build | {float(summary.get('parquet_build_ms') or 0.0):.2f} | {lake_text} |",
        f"| DuckDB `mart_source_funnel` query | {float(summary.get('duckdb_funnel_ms') or 0.0):.2f} | in-memory over Parquet |",
        "",
        "## LLM Telemetry Summary",
        "",
    ]

    if int(tel.get("logged_runs") or summary.get("logged_runs") or 0) == 0:
        lines.append("No JSONL telemetry runs logged yet.")
    else:
        lines.extend(
            [
                f"- **Logged Runs:** `{tel.get('logged_runs', 0)}`",
                f"- **LLM Calls:** `{tel.get('llm_calls', 0)}` (`ok={tel.get('llm_ok_calls', 0)}`, `error={tel.get('llm_error_calls', 0)}`)",
                f"- **Tokens:** `prompt={tel.get('prompt_tokens', 0)}`, `completion={tel.get('completion_tokens', 0)}`, `total={tel.get('total_tokens', 0)}`",
                f"- **Total LLM Latency (ms):** `{float(tel.get('total_llm_ms') or 0.0):.2f}`",
            ]
        )

    if int(tel.get("llm_calls") or 0) == 0:
        lines.append("")
        lines.append(
            "*(No live LLM evaluation calls recorded yet in runs.jsonl; run an evaluation sweep to populate token/latency baselines.)*"
        )

    lines.extend(["", "## Per-Source Yield", ""])
    if sources:
        lines.extend(
            [
                "| source | total_items | qualified_items (>=70) | avg_score |",
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for row in sources:
            avg_val = (
                f"{float(row['avg_score']):.2f}"
                if row.get("avg_score") is not None
                else "-"
            )
            lines.append(
                f"| {_md_cell(row.get('source'))} | {int(row.get('total_items') or 0)} | {int(row.get('qualified_items') or 0)} | {avg_val} |"
            )
    else:
        lines.append("No opportunities recorded in SQLite.")

    lines.append("")
    return "\n".join(lines)


def write_baseline_report(
    output_path: str | Path,
    db_path: str | None = None,
    telemetry_path: str | Path | None = None,
    include_lake: bool = True,
    include_excel_projection: bool = True,
) -> dict[str, Any]:
    """Measure live baseline and atomically write the Markdown report to output_path."""
    summary = measure_live_baseline(
        db_path=db_path,
        telemetry_path=telemetry_path,
        include_lake=include_lake,
        include_excel_projection=include_excel_projection,
    )
    markdown = render_baseline_markdown(summary)

    target = os.path.abspath(os.fspath(output_path))
    parent_dir = os.path.dirname(target)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir or ".",
            prefix=".baseline_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(markdown)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    summary["output_path"] = target
    return summary
