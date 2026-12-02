"""Stage 3: AI backlog evaluation pipeline with lock protection, hydration, and DLQ handling."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import time
from typing import Any, Callable

from src import telemetry
from src.core import config, dates, exporter, matcher, queue_store
from src.pipeline import hydrate, persist

TRANSIENT_ERROR_TOKENS = (
    "no api keys",
    "exhausted",
    "429",
    "503",
    "quota",
    "limit",
    "timeout",
    "timed out",
    "connection",
    "refused",
)


def has_ai_backend(cfg: Any = None, matcher_mod: Any = None) -> bool:
    """Return True when at least one Groq/Gemini API key or local Ollama backend is configured."""
    active_cfg = cfg or config
    active_matcher = matcher_mod or matcher
    return bool(
        active_matcher.get_groq_keys()
        or active_matcher.get_gemini_keys()
        or getattr(active_cfg, "USE_OLLAMA", False)
    )


def _invoke_tiered_eval(fn: Callable[..., Any], text: str, stage: str) -> Any:
    """Invoke a tiered evaluator, passing stage when supported by its signature."""
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if "stage" in params or accepts_kwargs:
            return fn(text, stage=stage)
    except (TypeError, ValueError):
        pass
    return fn(text)


def evaluate_backlog(
    limit: int = 0,
    sleep_s: float = 2.0,
    flush_size: int = 5,
    evaluate_fn: Callable[[str], tuple[Any, str | None]] | None = None,
    sleep_fn: Callable[[float], Any] | None = None,
    fetch_fn: Callable[..., Any] | None = None,
    cfg: Any = None,
    qs_mod: Any = None,
    exp_mod: Any = None,
    recorder: telemetry.RunRecorder | None = None,
    use_decision_gate: bool | None = None,
    stage: str = "backlog_eval",
    tiered_eval_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Evaluate queued backlog messages safely under PID lock and flush batches to persistence."""
    active_cfg = cfg or config
    active_qs = qs_mod or queue_store
    active_exp = exp_mod or exporter
    active_eval = evaluate_fn or matcher.evaluate_opportunity
    active_sleep = sleep_fn or time.sleep

    if use_decision_gate is not None:
        tiered_enabled = bool(use_decision_gate)
    else:
        tiered_enabled = (tiered_eval_fn is not None) or (
            os.getenv("HUNTER_TIERED_AI", "").strip().lower() in ("1", "true", "yes")
        )
    use_tiered = tiered_enabled and (evaluate_fn is None or tiered_eval_fn is not None)
    active_tiered_eval = tiered_eval_fn or matcher.evaluate_opportunity_tiered

    os.makedirs(active_cfg.DATA_DIR, exist_ok=True)
    active_qs.init_db()

    lock_path = os.path.join(active_cfg.DATA_DIR, "backlog_evaluation.lock")
    t0 = time.perf_counter()

    evaluated_count = 0
    flushed_count = 0
    dlq_count = 0
    skipped_count = 0
    rejected_system1_count = 0
    items_in = 0
    transient_stop = False
    had_fatal_error = False
    error_note = ""

    try:
        with active_qs.acquire_file_lock(lock_path, timeout=5.0):
            queue = active_qs.load_backlog()
            items_in = len(queue)
            if not queue:
                print("No pending messages in the backlog queue to evaluate.")
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                telemetry.record_stage(
                    "evaluate",
                    duration_ms=duration_ms,
                    status="ok",
                    items_in=0,
                    items_out=0,
                    recorder=recorder,
                )
                return {
                    "exit_code": 0,
                    "evaluated": 0,
                    "flushed": 0,
                    "dlq": 0,
                    "skipped": 0,
                    "rejected_system1": 0,
                    "transient_stop": False,
                }

            print(f"Loaded {len(queue)} pending item(s) from the backlog queue.")
            evaluated_opps: list[dict[str, Any]] = []
            eval_attempts = 0
            excel_target = getattr(active_cfg, "OUTPUT_EXCEL_FILE", config.OUTPUT_EXCEL_FILE)

            try:
                for idx, msg in enumerate(queue):
                    text = str(msg.get("text", "") or "")
                    msg_keys = persist.collect_msg_keys(msg)

                    if len(text.split()) < 10:
                        if msg_keys:
                            active_qs.remove_from_backlog(msg_keys)
                        skipped_count += 1
                        continue

                    if msg_keys and active_qs.is_processed_or_suppressed(msg_keys):
                        title_preview = msg.get("title", "") or msg.get("opportunity_title", "")
                        print(
                            f"  [{idx + 1}/{len(queue)}] Already processed or suppressed. "
                            f"Skipping '{title_preview[:40]}'..."
                        )
                        active_qs.remove_from_backlog(msg_keys)
                        skipped_count += 1
                        continue

                    raw_deadline = msg.get("deadline")
                    if raw_deadline and dates.is_deadline_expired(raw_deadline):
                        print(
                            f"  [{idx + 1}/{len(queue)}] Expired deadline ({raw_deadline}). "
                            "Suppressing and skipping."
                        )
                        if msg_keys:
                            active_qs.mark_suppressed(msg_keys, reason="expired_pre_eval")
                            active_qs.remove_from_backlog(msg_keys)
                        skipped_count += 1
                        continue

                    if limit > 0 and eval_attempts >= limit:
                        print(f"\nReached evaluation cap (--limit={limit}). Stopping cleanly.")
                        break

                    eval_text, hydrated_msg = hydrate.hydrate_message(msg, fetch_fn=fetch_fn)

                    print(f"Evaluating item {idx + 1}/{len(queue)}...")
                    eval_attempts += 1
                    if use_tiered:
                        outcome = _invoke_tiered_eval(active_tiered_eval, eval_text, stage)
                        if isinstance(outcome, tuple) and len(outcome) >= 2:
                            opp, error_msg = outcome[0], outcome[1]
                        else:
                            route = str(getattr(outcome, "route", "") or "").lower()
                            if route == "reject":
                                print(
                                    f"  [{idx + 1}/{len(queue)}] System-1 rejected (no LLM call). "
                                    "Suppressing and skipping."
                                )
                                if msg_keys:
                                    active_qs.mark_suppressed(msg_keys, reason="system1_reject")
                                    active_qs.remove_from_backlog(msg_keys)
                                rejected_system1_count += 1
                                continue
                            opp = getattr(outcome, "extraction", None)
                            error_msg = getattr(outcome, "error", None)
                    else:
                        opp, error_msg = active_eval(eval_text)

                    if opp:
                        persist.enrich_application_link(opp, hydrated_msg)
                        opp.deadline = dates.normalize_deadline(opp.deadline)
                        evaluated_opps.append({"opp": opp, "msg": hydrated_msg})
                        evaluated_count += 1

                        if flush_size > 0 and len(evaluated_opps) >= flush_size:
                            print("\n[Auto-Save] Saving batch to Excel & SQLite...")
                            batch_len = len(evaluated_opps)
                            if not persist.flush_evaluated_batch(
                                evaluated_opps,
                                excel_path=excel_target,
                                cfg=active_cfg,
                                exp_mod=active_exp,
                                qs_mod=active_qs,
                                recorder=recorder,
                            ):
                                had_fatal_error = True
                                error_note = "Batch flush failed"
                                break
                            flushed_count += batch_len
                            print("Batch successfully secured.")
                    else:
                        err_lower = (error_msg or "").lower()
                        is_transient = (not error_msg) or any(
                            tok in err_lower for tok in TRANSIENT_ERROR_TOKENS
                        )
                        if is_transient:
                            transient_stop = True
                            error_note = error_msg or "Unknown transient error"
                            print(f"\n[!] API/Config limitation: {error_note}")
                            print("[!] Preserving all remaining backlog items for the next run.")
                            batch_len = len(evaluated_opps)
                            if evaluated_opps:
                                if persist.flush_evaluated_batch(
                                    evaluated_opps,
                                    excel_path=excel_target,
                                    cfg=active_cfg,
                                    exp_mod=active_exp,
                                    qs_mod=active_qs,
                                    recorder=recorder,
                                ):
                                    flushed_count += batch_len
                                else:
                                    had_fatal_error = True
                            break

                        print(f"  [!] Permanent content error ({error_msg}). Moving item to DLQ...")
                        dlq_count += 1
                        failed_msg = {
                            "timestamp": dt.datetime.now().isoformat(),
                            "source": hydrated_msg.get("source", hydrated_msg.get("sender", "Unknown")),
                            "link": hydrated_msg.get("link", ""),
                            "raw_text": text,
                            "error_reason": error_msg,
                        }
                        dlq_file = getattr(active_cfg, "DLQ_FILE", config.DLQ_FILE)
                        dlq_parent = os.path.dirname(os.path.abspath(dlq_file))
                        if dlq_parent:
                            os.makedirs(dlq_parent, exist_ok=True)
                        with open(dlq_file, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps(failed_msg, ensure_ascii=False) + "\n")
                        if msg_keys:
                            active_qs.remove_from_backlog(msg_keys)

                    if sleep_s and sleep_s > 0:
                        active_sleep(sleep_s)
            except KeyboardInterrupt:
                print("\n[!] Script manually stopped by user. Saving current progress...")
            except Exception as exc:
                print(f"\n[!] Unexpected evaluation error: {exc}")
                had_fatal_error = True
                error_note = str(exc)
            finally:
                if evaluated_opps:
                    batch_len = len(evaluated_opps)
                    print(f"\nExporting final batch of {batch_len} opportunities to {excel_target}...")
                    if persist.flush_evaluated_batch(
                        evaluated_opps,
                        excel_path=excel_target,
                        cfg=active_cfg,
                        exp_mod=active_exp,
                        qs_mod=active_qs,
                        recorder=recorder,
                    ):
                        flushed_count += batch_len
                        print("Data safely saved.")
                    else:
                        had_fatal_error = True
                        error_note = error_note or "Final batch flush failed"
                else:
                    print("\nBacklog run complete.")
    except (TimeoutError, BlockingIOError):
        print("\n  [!] Another process is already actively evaluating the backlog.")
        print("  [!] Skipping duplicate evaluation to save tokens and prevent collisions.")
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        telemetry.record_stage(
            "evaluate",
            duration_ms=duration_ms,
            status="skipped",
            items_in=0,
            items_out=0,
            error="lock contention",
            recorder=recorder,
        )
        return {
            "exit_code": 0,
            "evaluated": 0,
            "flushed": 0,
            "dlq": 0,
            "skipped": 0,
            "rejected_system1": 0,
            "transient_stop": False,
        }

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    exit_code = 1 if had_fatal_error else 0
    stage_status = "error" if had_fatal_error else ("partial" if transient_stop else "ok")
    telemetry.record_stage(
        "evaluate",
        duration_ms=duration_ms,
        status=stage_status,
        items_in=items_in,
        items_out=evaluated_count,
        error=error_note,
        recorder=recorder,
    )

    return {
        "exit_code": exit_code,
        "evaluated": evaluated_count,
        "flushed": flushed_count,
        "dlq": dlq_count,
        "skipped": skipped_count,
        "rejected_system1": rejected_system1_count,
        "transient_stop": transient_stop,
    }
