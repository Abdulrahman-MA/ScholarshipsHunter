import datetime
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(BASE_DIR, "src"))

from core import config, queue_store


def log(msg: str):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted = f"[{timestamp}] {msg}"
    print(formatted, flush=True)

    log_file = os.path.join(config.DATA_DIR, "daily_scheduler.log")
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(formatted + "\n")
    except Exception as exc:
        print(
            f"[WARNING] Could not write to {log_file}: {exc}",
            file=sys.stderr,
            flush=True,
        )


def _run_step(
    step_label: str,
    script_name: str,
    cmd: list[str],
    env: dict[str, str],
    timeout_sec: int,
    ok_msg: str,
) -> int:
    log(step_label)
    try:
        proc = subprocess.run(cmd, cwd=BASE_DIR, env=env, timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        log(f"[ERROR] {script_name} timed out after {timeout_sec}s.")
        return 1

    if proc.returncode != 0:
        log(f"[ERROR] {script_name} exited with returncode: {proc.returncode}")
        return proc.returncode

    log(ok_msg)
    return 0


def main():
    force = "--force" in sys.argv
    today_str = datetime.date.today().isoformat()
    last_run_file = os.path.join(config.DATA_DIR, "last_daily_run.txt")
    lock_path = os.path.join(config.DATA_DIR, "daily_runner.lock")

    try:
        with queue_store.acquire_file_lock(lock_path, timeout=2.0):
            log("=" * 60)
            log("SCHOLARSHIPS HUNTER - DAILY AUTOMATED RUNNER")
            log("=" * 60)

            if os.path.exists(last_run_file) and not force:
                try:
                    with open(last_run_file, "r", encoding="utf-8") as f:
                        last_run = f.read().strip()
                    if last_run == today_str:
                        log(
                            f"[SKIP] Scholarships Hunter has already executed today ({today_str}). Exiting cleanly."
                        )
                        log("=" * 60)
                        return 0
                except Exception as e:
                    log(f"[WARNING] Could not read last run file: {e}")

            log(f"[*] Starting daily sweep for date: {today_str} (Force: {force})...")

            python_exe = sys.executable
            run_all_script = os.path.join(BASE_DIR, "run_all.py")
            deep_eval_script = os.path.join(BASE_DIR, "src", "utils", "deep_evaluator.py")
            clean_excel_script = os.path.join(BASE_DIR, "src", "utils", "clean_excel.py")

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            steps = [
                (
                    "[Step 1/3] Running multi-source orchestrator (run_all.py)...",
                    "run_all.py",
                    [python_exe, run_all_script],
                    1800,
                    "[Step 1/3 OK] Ingestion & backlog evaluation finished.",
                ),
                (
                    "[Step 2/3] Running Deep Website Evaluator (Batch of 100 rows)...",
                    "deep_evaluator.py",
                    [python_exe, deep_eval_script, "--auto", "--all-sources", "--limit", "100"],
                    1800,
                    "[Step 2/3 OK] Daily 100-row deep evaluation completed successfully.",
                ),
                (
                    "[Step 3/3] Running Excel Cleaner & Lifecycle Sweeper...",
                    "clean_excel.py",
                    [python_exe, clean_excel_script, "--auto"],
                    300,
                    "[Step 3/3 OK] Expired deadlines swept and dates normalized.",
                ),
            ]

            failed_steps: list[str] = []
            first_nonzero_rc = 0
            for step_label, script_name, cmd, timeout_sec, ok_msg in steps:
                rc = _run_step(step_label, script_name, cmd, env, timeout_sec, ok_msg)
                if rc != 0:
                    failed_steps.append(f"{script_name} (rc={rc})")
                    if first_nonzero_rc == 0:
                        first_nonzero_rc = rc

            if failed_steps:
                log(
                    f"[FAILED] Skipping {last_run_file} update because step(s) failed: {', '.join(failed_steps)}."
                )
                log("=" * 60)
                return first_nonzero_rc or 1

            with open(last_run_file, "w", encoding="utf-8") as f:
                f.write(today_str)

            log("[SUCCESS] All daily tasks finished. Tracker updated.")
            log("=" * 60)
            return 0
    except TimeoutError as exc:
        log(f"[SKIP] Another daily_runner instance is already running ({exc}). Exiting cleanly.")
        return 0
    except Exception as ex:
        log(f"[FATAL] Failed to execute daily runner: {ex}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
