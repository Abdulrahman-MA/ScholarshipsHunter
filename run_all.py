import asyncio
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, matcher, queue_store

PIPELINE_TIMEOUT_S = int(os.getenv("HUNTER_PIPELINE_TIMEOUT_S", "900"))
STREAM_LIMIT = 1024 * 1024  # 1 MiB line limit for verbose subprocess logs


async def stream_output(name: str, stream, is_stderr: bool = False) -> None:
    while True:
        line = await stream.readline()
        if not line:
            break
        text = line.decode("utf-8", errors="replace").rstrip()
        if text:
            prefix = f"[{name} ERROR]" if is_stderr else f"[{name}]"
            print(f"{prefix} {text}", flush=True)


async def run_pipeline(name: str, command: list[str], timeout_s: int = PIPELINE_TIMEOUT_S) -> tuple[str, int]:
    print(f"[{name}] [*] Starting pipeline...", flush=True)

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=ROOT_DIR,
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


def _has_ai_backend() -> bool:
    return bool(
        matcher.get_groq_keys()
        or matcher.get_gemini_keys()
        or getattr(config, "USE_OLLAMA", False)
    )


async def main() -> int:
    print("=" * 60, flush=True)
    print(" STARTING ASYNC SCHOLARSHIPS HUNTER ORCHESTRATOR ", flush=True)
    print(" Running all multi-source pipelines concurrently...", flush=True)
    print("=" * 60, flush=True)

    python_exe = sys.executable

    pipelines = [
        run_pipeline(
            "PortalFeeds",
            [
                python_exe,
                os.path.join(SRC_DIR, "scrapers", "portal_feeds.py"),
                "--portal",
                "all",
                "--pages",
                "2",
                "--include-seeds",
                "--no-eval",
            ],
        ),
        run_pipeline("OpportunityGenie", [python_exe, os.path.join(SRC_DIR, "scrapers", "opportunitygenie.py")]),
        run_pipeline("CatchThatScholarship", [python_exe, os.path.join(SRC_DIR, "scrapers", "catchthatscholarship.py")]),
        run_pipeline("GradSchoolShopper", [python_exe, os.path.join(SRC_DIR, "scrapers", "gradschoolshopper.py")]),
        run_pipeline("ProFellow", [python_exe, os.path.join(SRC_DIR, "scrapers", "profellow.py"), "--no-eval"]),
        run_pipeline("WeMakeScholars", [python_exe, os.path.join(SRC_DIR, "scrapers", "wemakescholars.py"), "--pages", "3", "--no-eval"]),
        run_pipeline("MastersPortal", [python_exe, os.path.join(SRC_DIR, "scrapers", "mastersportal.py"), "--pages", "1", "--no-eval"]),
        run_pipeline("HussainSilat", [python_exe, os.path.join(SRC_DIR, "scrapers", "hussainsilat.py"), "--no-eval"]),
    ]

    results = list(await asyncio.gather(*pipelines))

    pending = queue_store.load_backlog()
    if pending:
        if _has_ai_backend():
            print(
                f"\n[Orchestrator] Evaluating {len(pending)} newly queued opportunities with rotating AI pool...",
                flush=True,
            )
            eval_result = await run_pipeline(
                "BacklogEvaluator",
                [python_exe, os.path.join(SRC_DIR, "main.py"), "--mode", "backlog"],
                timeout_s=max(PIPELINE_TIMEOUT_S, 1800),
            )
            results.append(eval_result)
        else:
            print(
                f"\n[Orchestrator] {len(pending)} item(s) queued in backlog, but no Groq/Gemini API keys or Ollama configured. Skipping BacklogEvaluator.",
                flush=True,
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

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
