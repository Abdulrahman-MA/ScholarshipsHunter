import argparse
import os
import subprocess
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SRC_DIR)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, exporter, http_client, portal_sources, queue_store
from core import dates as dates
from core.matcher import evaluate_opportunity
from pipeline.evaluate import TRANSIENT_ERROR_TOKENS as TRANSIENT_ERROR_TOKENS
from pipeline.evaluate import evaluate_backlog
from pipeline.persist import (
    collect_msg_keys,
    enrich_application_link,
    flush_evaluated_batch,
    is_aggregator_url,
)
from src import telemetry


def _is_aggregator_url(url: str) -> bool:
    return is_aggregator_url(url, hosts_fn=portal_sources.get_aggregator_hosts)


def _enrich_application_link(opp, msg: dict) -> None:
    enrich_application_link(opp, msg, is_agg_fn=_is_aggregator_url)


def _collect_msg_keys(msg: dict) -> list[str]:
    return collect_msg_keys(msg)


def _flush_evaluated(evaluated_opps: list[dict]) -> bool:
    return flush_evaluated_batch(
        evaluated_opps,
        excel_path=config.OUTPUT_EXCEL_FILE,
        cfg=config,
        exp_mod=exporter,
        qs_mod=queue_store,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="ScholarshipsHunter Portal & Backlog Evaluator")
    parser.add_argument("--mode", type=str, choices=["backlog", "portals"], default="backlog", help="Execution mode")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of backlog items to evaluate (0 = all)")
    parser.add_argument(
        "--tiered",
        action="store_true",
        help="Enable System-1 decision gate and fast/strong tiered extraction.",
    )
    args = parser.parse_args()

    with telemetry.RunRecorder(f"main:{args.mode}") as recorder:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        queue_store.init_db()

        if args.mode == "portals":
            portal_script = os.path.join(SRC_DIR, "scrapers", "portal_feeds.py")
            print("[Mode: portals] Harvesting configured portals and seed links before evaluation...")
            t0 = time.perf_counter()
            harvest_proc = subprocess.run(
                [sys.executable, portal_script, "--portal", "all", "--pages", "2", "--include-seeds", "--no-eval"],
                check=False,
            )
            duration_ms = (time.perf_counter() - t0) * 1000.0
            recorder.record_stage(
                "PortalFeeds",
                duration_ms=duration_ms,
                status="ok" if harvest_proc.returncode == 0 else "error",
                error="" if harvest_proc.returncode == 0 else f"exit_code={harvest_proc.returncode}",
            )
            if harvest_proc.returncode != 0:
                print(f"[!] Portal harvest failed with exit code {harvest_proc.returncode}")
                recorder.set_exit_code(harvest_proc.returncode)
                return harvest_proc.returncode

        eval_kwargs = {
            "limit": args.limit,
            "sleep_s": 2.0,
            "flush_size": 5,
            "evaluate_fn": evaluate_opportunity,
            "sleep_fn": time.sleep,
            "fetch_fn": http_client.fetch_url,
            "cfg": config,
            "qs_mod": queue_store,
            "exp_mod": exporter,
            "recorder": recorder,
        }
        if args.tiered:
            eval_kwargs["use_decision_gate"] = True
        result = evaluate_backlog(**eval_kwargs)

        if isinstance(result, dict):
            if result.get("exit_code") is not None:
                rc = int(result["exit_code"])
            elif result.get("had_fatal_error") or result.get("fatal_error") or result.get("status") == "error":
                rc = 1
            else:
                rc = 0
        else:
            rc = 0

        recorder.set_exit_code(rc)
        return rc


if __name__ == "__main__":
    sys.exit(main())
