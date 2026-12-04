import asyncio
import inspect
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, matcher, queue_store
from pipeline.evaluate import has_ai_backend
from pipeline.ingest import run_ingest, run_pipeline
from pipeline.ingest import stream_output as stream_output
from src import telemetry

PIPELINE_TIMEOUT_S = int(os.getenv("HUNTER_PIPELINE_TIMEOUT_S", "900"))
STREAM_LIMIT = 1024 * 1024  # 1 MiB line limit for verbose subprocess logs


def _has_ai_backend() -> bool:
    return has_ai_backend(cfg=config, matcher_mod=matcher)


def _extract_ingest_results(ingest_output) -> list[tuple[str, int]]:
    if isinstance(ingest_output, list):
        raw = ingest_output
    elif isinstance(ingest_output, dict):
        raw = (
            ingest_output.get("results")
            or ingest_output.get("sources")
            or ingest_output.get("pipelines")
            or []
        )
    else:
        raw = []

    results: list[tuple[str, int]] = []
    if isinstance(raw, dict):
        for name, val in raw.items():
            if isinstance(val, dict):
                rc = int(val.get("rc", val.get("returncode", val.get("exit_code", 0))))
            else:
                rc = int(val)
            results.append((str(name), rc))
        return results

    for item in raw:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            results.append((str(item[0]), int(item[1])))
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("source") or "Unknown")
            rc = int(item.get("rc", item.get("returncode", item.get("exit_code", 0))))
            results.append((name, rc))
    return results


async def main() -> int:
    print("=" * 60, flush=True)
    print(" STARTING ASYNC SCHOLARSHIPS HUNTER ORCHESTRATOR ", flush=True)
    print(" Running all multi-source pipelines concurrently...", flush=True)
    print("=" * 60, flush=True)

    python_exe = sys.executable

    with telemetry.RunRecorder("run_all") as recorder:
        ingest_out = run_ingest(timeout_s=PIPELINE_TIMEOUT_S, recorder=recorder)
        if inspect.isawaitable(ingest_out):
            ingest_out = await ingest_out
        results = _extract_ingest_results(ingest_out)

        if not recorder.to_dict().get("source_yield"):
            for name, rc in results:
                recorder.record_source_yield(source=name, exit_code=rc)

        pending = queue_store.load_backlog()
        if pending:
            if _has_ai_backend():
                print(
                    f"\n[Orchestrator] Evaluating {len(pending)} newly queued opportunities with rotating AI pool...",
                    flush=True,
                )
                t0 = time.perf_counter()
                eval_result = await run_pipeline(
                    "BacklogEvaluator",
                    [python_exe, os.path.join(SRC_DIR, "main.py"), "--mode", "backlog"],
                    timeout_s=max(PIPELINE_TIMEOUT_S, 1800),
                )
                duration_ms = (time.perf_counter() - t0) * 1000.0
                results.append(eval_result)
                recorder.record_stage(
                    "BacklogEvaluator",
                    duration_ms=duration_ms,
                    status="ok" if eval_result[1] == 0 else "error",
                    items_in=len(pending),
                    error="" if eval_result[1] == 0 else f"exit_code={eval_result[1]}",
                )
            else:
                print(
                    f"\n[Orchestrator] {len(pending)} item(s) queued in backlog, but no Groq/Gemini API keys or Ollama configured. Skipping BacklogEvaluator.",
                    flush=True,
                )
                recorder.record_stage(
                    "BacklogEvaluator",
                    duration_ms=0.0,
                    status="skipped",
                    items_in=len(pending),
                    error="no_ai_backend",
                )

        passed = [(n, rc) for n, rc in results if rc == 0]
        failed = [(n, rc) for n, rc in results if rc != 0]

        print("\n" + "=" * 60, flush=True)
        print(" PIPELINE EXECUTION SUMMARY ", flush=True)
        print("=" * 60, flush=True)
        for name, rc in results:
            status_label = "PASS (0)" if rc == 0 else f"FAIL ({rc})"
            print(f"  {name:<24} : {status_label}", flush=True)
        print("-" * 60, flush=True)
        print(f"  Total: {len(results)} | Passed: {len(passed)} | Failed: {len(failed)}", flush=True)
        print("=" * 60, flush=True)

        exit_code = 1 if failed else 0
        recorder.set_exit_code(exit_code)
        return exit_code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
