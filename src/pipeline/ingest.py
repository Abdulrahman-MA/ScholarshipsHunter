"""Stage 1: Multi-source asynchronous ingestion pipeline."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
import os
import sys
import time
from typing import Any, Callable, NamedTuple

from src import telemetry
from src.core import config, queue_store

PIPELINE_TIMEOUT_S = int(os.getenv("HUNTER_PIPELINE_TIMEOUT_S", "900"))
STREAM_LIMIT = 1024 * 1024  # 1 MiB line limit for verbose subprocess logs


class PipelineSpec(NamedTuple):
    name: str
    command: list[str]


PIPELINE_SPECS: dict[str, PipelineSpec] = {
    "portal_feeds": PipelineSpec(
        "PortalFeeds",
        ["src/scrapers/portal_feeds.py", "--portal", "all", "--pages", "2", "--include-seeds", "--no-eval"],
    ),
    "opportunitygenie": PipelineSpec(
        "OpportunityGenie",
        ["src/scrapers/opportunitygenie.py"],
    ),
    "catchthatscholarship": PipelineSpec(
        "CatchThatScholarship",
        ["src/scrapers/catchthatscholarship.py"],
    ),
    "gradschoolshopper": PipelineSpec(
        "GradSchoolShopper",
        ["src/scrapers/gradschoolshopper.py"],
    ),
    "profellow": PipelineSpec(
        "ProFellow",
        ["src/scrapers/profellow.py", "--no-eval"],
    ),
    "wemakescholars": PipelineSpec(
        "WeMakeScholars",
        ["src/scrapers/wemakescholars.py", "--pages", "3", "--no-eval"],
    ),
    "mastersportal": PipelineSpec(
        "MastersPortal",
        ["src/scrapers/mastersportal.py", "--pages", "1", "--no-eval"],
    ),
    "hussainsilat": PipelineSpec(
        "HussainSilat",
        ["src/scrapers/hussainsilat.py", "--no-eval"],
    ),
}


async def stream_output(name: str, stream: Any, is_stderr: bool = False) -> None:
    """Read lines from an async subprocess stream and forward them with a source prefix."""
    if stream is None:
        return
    while True:
        line = await stream.readline()
        if not line:
            break
        text = line.decode("utf-8", errors="replace").rstrip()
        if text:
            prefix = f"[{name} ERROR]" if is_stderr else f"[{name}]"
            print(f"{prefix} {text}", flush=True)


async def run_pipeline(
    name: str,
    command: list[str],
    timeout_s: int = PIPELINE_TIMEOUT_S,
    root_dir: str | None = None,
) -> tuple[str, int]:
    """Execute a single scraper subprocess asynchronously with streaming logs and timeout."""
    print(f"[{name}] [*] Starting pipeline...", flush=True)

    cwd = root_dir or config.BASE_DIR
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=STREAM_LIMIT,
            env=env,
        )
        await asyncio.wait_for(
            asyncio.gather(
                stream_output(name, process.stdout, is_stderr=False),
                stream_output(name, process.stderr, is_stderr=True),
                process.wait(),
            ),
            timeout=timeout_s,
        )
        rc = process.returncode if process.returncode is not None else 1
    except asyncio.TimeoutError:
        print(f"[{name}] [FAIL] Timed out after {timeout_s}s; terminating process.", flush=True)
        if process is not None:
            try:
                process.kill()
                await process.wait()
            except Exception:
                pass
        return (name, 124)
    except Exception as exc:
        print(f"[{name}] [FAIL] Failed to launch process: {exc}", flush=True)
        return (name, 1)

    if rc == 0:
        print(f"[{name}] [OK] Finished successfully.", flush=True)
    else:
        print(f"[{name}] [FAIL] Failed with exit code {rc}.", flush=True)
    return (name, rc)


def _resolve_sources(sources: list[str] | None) -> list[str]:
    if not sources:
        return list(PIPELINE_SPECS.keys())
    selected: list[str] = []
    for raw in sources:
        key = str(raw).strip()
        if key not in PIPELINE_SPECS:
            valid = ", ".join(PIPELINE_SPECS.keys())
            raise ValueError(f"Unknown ingest source {raw!r}. Valid sources: {valid}")
        if key not in selected:
            selected.append(key)
    return selected


def _build_command(python_exe: str, spec_cmd: list[str], resolved_root: str) -> list[str]:
    if not spec_cmd:
        return [python_exe]
    script_path = spec_cmd[0]
    if not os.path.isabs(script_path):
        script_path = os.path.join(resolved_root, script_path)
    return [python_exe, script_path, *spec_cmd[1:]]


async def _invoke_runner(
    runner_fn: Callable[..., Any],
    name: str,
    command: list[str],
    timeout_s: int,
    root_dir: str,
) -> tuple[str, int]:
    try:
        sig = inspect.signature(runner_fn)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {}
        if has_varkw or "timeout_s" in params:
            kwargs["timeout_s"] = timeout_s
        if has_varkw or "root_dir" in params:
            kwargs["root_dir"] = root_dir
    except (TypeError, ValueError):
        kwargs = {"timeout_s": timeout_s, "root_dir": root_dir}

    result = runner_fn(name, command, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    res_name, rc = result
    return str(res_name), int(rc)


async def _run_batch(
    selected_keys: list[str],
    resolved_timeout: int,
    resolved_python: str,
    resolved_root: str,
    active_runner: Callable[..., Any],
) -> list[dict[str, Any]]:
    async def _run_one(key: str) -> dict[str, Any]:
        spec = PIPELINE_SPECS[key]
        cmd = _build_command(resolved_python, spec.command, resolved_root)
        t_src = time.perf_counter()
        try:
            res_name, rc = await _invoke_runner(
                active_runner,
                spec.name,
                cmd,
                resolved_timeout,
                resolved_root,
            )
        except Exception as exc:
            print(f"[{spec.name}] [FAIL] Runner raised exception: {exc}", flush=True)
            res_name, rc = spec.name, 1
        src_duration_ms = round((time.perf_counter() - t_src) * 1000.0, 2)
        return {
            "source": key,
            "name": res_name,
            "rc": rc,
            "duration_ms": src_duration_ms,
        }

    return list(await asyncio.gather(*(_run_one(key) for key in selected_keys)))


def run_ingest(
    sources: list[str] | None = None,
    timeout_s: int | None = None,
    python_exe: str | None = None,
    root_dir: str | None = None,
    recorder: telemetry.RunRecorder | None = None,
    runner_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run selected scraper pipelines concurrently, track backlog yield, and record telemetry."""
    selected_keys = _resolve_sources(sources)
    resolved_root = root_dir or config.BASE_DIR
    resolved_python = python_exe or sys.executable
    resolved_timeout = PIPELINE_TIMEOUT_S if timeout_s is None else int(timeout_s)
    active_runner = runner_fn or run_pipeline

    queue_store.init_db()
    pending_before = len(queue_store.load_backlog())

    t0 = time.perf_counter()
    coro = _run_batch(
        selected_keys=selected_keys,
        resolved_timeout=resolved_timeout,
        resolved_python=resolved_python,
        resolved_root=resolved_root,
        active_runner=active_runner,
    )
    try:
        asyncio.get_running_loop()
        in_running_loop = True
    except RuntimeError:
        in_running_loop = False

    if in_running_loop:
        with ThreadPoolExecutor(max_workers=1) as pool:
            results = pool.submit(asyncio.run, coro).result()
    else:
        results = asyncio.run(coro)

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    pending_after = len(queue_store.load_backlog())

    for entry in results:
        telemetry.record_source_yield(
            source=entry["source"],
            duration_ms=entry["duration_ms"],
            exit_code=entry["rc"],
            recorder=recorder,
        )

    passed = [entry for entry in results if entry["rc"] == 0]
    failed = [entry for entry in results if entry["rc"] != 0]

    telemetry.record_stage(
        "ingest",
        duration_ms=duration_ms,
        status="error" if failed else "ok",
        items_in=pending_before,
        items_out=pending_after,
        error=f"{len(failed)} source(s) failed" if failed else "",
        recorder=recorder,
    )

    return {
        "exit_code": 1 if failed else 0,
        "results": results,
        "passed": passed,
        "failed": failed,
        "duration_ms": duration_ms,
        "pending_after": pending_after,
    }
