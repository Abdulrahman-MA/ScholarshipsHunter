"""CLI for paper/SOP review, applicant profiles, application checklists, and deadline ICS export."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

from pydantic import BaseModel

from src.assist.review import (
    list_rubrics,
    load_rubric,
    render_review_markdown,
    review_document,
)
from src.core import config

_DATE_YYYY_MM_DD_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _to_serializable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _to_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_serializable(v) for v in obj]
    return obj


def _print_json(payload: Any) -> None:
    print(json.dumps(_to_serializable(payload), indent=2, ensure_ascii=False))


def _read_text_arg(file_path: str | None, inline_text: str | None, label: str) -> str | None:
    if file_path is not None and inline_text is not None:
        raise ValueError(f"Specify either --{label} or --{label}-text, not both.")
    if file_path is not None:
        if file_path == "-":
            return sys.stdin.read()
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"{label} file not found: {path}")
        return path.read_text(encoding="utf-8")
    if inline_text is not None:
        return sys.stdin.read() if inline_text == "-" else inline_text
    return None


def _write_output(path_str: str | None, content: str) -> str | None:
    if not path_str:
        return None
    out_path = Path(path_str)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    return str(out_path)


def _opportunity_to_text(opp: Any) -> str:
    data = _to_serializable(opp)
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return str(data)
    parts: list[str] = []
    for key, val in data.items():
        if val is None or val == "" or val == []:
            continue
        if isinstance(val, (list, dict)):
            val_str = json.dumps(val, ensure_ascii=False)
        else:
            val_str = str(val)
        parts.append(f"{key}: {val_str}")
    return "\n".join(parts)


def _parse_reminder_days(raw: str) -> tuple[int, ...]:
    parts = [part.strip() for part in str(raw).split(",") if part.strip()]
    if not parts:
        raise ValueError("--days must contain at least one integer (e.g. 14,7,1).")
    days: list[int] = []
    for part in parts:
        try:
            val = int(part)
        except ValueError as exc:
            raise ValueError(f"Invalid reminder day value: {part!r}") from exc
        if val < 0:
            raise ValueError(f"Reminder days must be non-negative: {val}")
        days.append(val)
    return tuple(days)


def _load_dated_opportunities_readonly(
    db_path: str | Path | None = None,
    key_filter: str | None = None,
    limit: int = 25,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    resolved = Path(db_path or getattr(config, "DB_FILE", None) or config.PROCESSED_SQLITE_DB)
    if not resolved.is_file():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")

    uri = f"{resolved.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT *
            FROM opportunities
            WHERE COALESCE(archived, 0) = 0
              AND LOWER(COALESCE(status, '')) NOT IN (
                  'done', 'applied', 'completed', 'submitted',
                  'delete', 'deleted', 'skip', 'skipped', 'dismiss', 'dismissed'
              )
              AND deadline IS NOT NULL
              AND TRIM(deadline) != ''
            ORDER BY deadline ASC, canonical_key ASC
            """
        ).fetchall()
    finally:
        conn.close()

    today_iso = dt.date.today().isoformat()
    needle = (key_filter or "").strip().lower()
    matched: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        deadline = str(item.get("deadline") or "").strip()
        if not _DATE_YYYY_MM_DD_RE.match(deadline):
            continue
        if not include_expired and deadline < today_iso:
            continue
        if needle:
            haystack = " ".join(
                str(item.get(col) or "")
                for col in ("canonical_key", "title", "web_source", "institution", "link", "canonical_url")
            ).lower()
            if needle not in haystack:
                continue
        matched.append(item)
        if limit > 0 and len(matched) >= limit:
            break
    return matched


def _cmd_rubrics(args: argparse.Namespace) -> int:
    names = list_rubrics(rubrics_dir=args.rubrics_dir)
    entries: list[dict[str, Any]] = []
    for name in names:
        try:
            rubric = load_rubric(name, rubrics_dir=args.rubrics_dir)
            entries.append(
                {
                    "key": name,
                    "id": rubric.id,
                    "name": rubric.name,
                    "version": rubric.version,
                    "criteria_count": len(rubric.criteria),
                    "description": rubric.description,
                }
            )
        except Exception as exc:
            entries.append({"key": name, "error": str(exc)})

    if args.json:
        _print_json({"rubrics": entries, "count": len(entries)})
    else:
        if not entries:
            print("No rubrics found.")
            return 0
        for entry in entries:
            if "error" in entry:
                print(f"- {entry['key']} (error: {entry['error']})")
            else:
                print(
                    f"- {entry['key']}: {entry['name']} "
                    f"(id={entry['id']}, v{entry['version']}, criteria={entry['criteria_count']})"
                )
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    doc_text = _read_text_arg(args.doc, args.doc_text, "doc")
    if doc_text is None:
        raise ValueError("Provide --doc or --doc-text.")

    opp_sources = sum(
        [
            args.opp is not None,
            args.opp_text is not None,
            bool(args.key),
        ]
    )
    if opp_sources > 1:
        raise ValueError("Specify at most one of --opp, --opp-text, or --key.")

    opp_text = _read_text_arg(args.opp, args.opp_text, "opp")
    if opp_text is None:
        if args.key:
            from src.assist.applier import load_opportunity_from_store

            opp = load_opportunity_from_store(args.key, db_path=args.db)
            if opp is None:
                raise LookupError(f"No opportunity found matching key/query: {args.key!r}")
            opp_text = _opportunity_to_text(opp)
        else:
            opp_text = ""

    report = review_document(
        document_text=doc_text,
        opportunity_text=opp_text,
        rubric=args.rubric,
        rubrics_dir=args.rubrics_dir,
    )
    markdown = render_review_markdown(report)
    written_path = _write_output(args.output, markdown)

    if args.json:
        payload = _to_serializable(report)
        if written_path and isinstance(payload, dict):
            payload["output_path"] = written_path
        _print_json(payload)
    else:
        print(markdown, end="" if markdown.endswith("\n") else "\n")
        if written_path:
            print(f"Report written to {written_path}")
    return 0


def _cmd_profiles(args: argparse.Namespace) -> int:
    from src.assist.profiles import list_profiles, load_profile, save_profile_to_store

    discovered = list_profiles(profiles_dir=args.profiles_dir, db_path=args.db)
    synced: list[str] = []
    if args.sync_store:
        for entry in discovered:
            if entry.get("source") != "file":
                continue
            source = entry.get("path") or entry.get("id")
            if not source:
                continue
            profile = load_profile(source, profiles_dir=args.profiles_dir, db_path=args.db)
            save_profile_to_store(profile, db_path=args.db)
            synced.append(profile.id)

    profiles = list_profiles(profiles_dir=args.profiles_dir, db_path=args.db) if args.sync_store else discovered
    if args.json:
        payload: dict[str, Any] = {
            "profiles": _to_serializable(profiles),
            "count": len(profiles) if isinstance(profiles, (list, tuple, dict)) else 0,
        }
        if args.sync_store:
            payload["synced"] = synced
        _print_json(payload)
    else:
        if args.sync_store:
            print(f"Synced {len(synced)} profile(s) to SQLite store: {', '.join(synced) if synced else 'none'}")
        if not profiles:
            print("No profiles found.")
            return 0
        for entry in profiles:
            data = _to_serializable(entry)
            if isinstance(data, dict):
                pid = data.get("id") or "unknown"
                name = data.get("name") or pid
                source = data.get("source") or ""
                degree = data.get("degree_held") or ""
                field = data.get("field") or ""
                details = ", ".join(part for part in (degree, field) if part)
                suffix = f" ({details})" if details else ""
                src_tag = f" [{source}]" if source else ""
                print(f"- {pid}: {name}{suffix}{src_tag}")
            else:
                print(f"- {data}")
    return 0


def _cmd_checklist(args: argparse.Namespace) -> int:
    from src.assist.applier import (
        build_application_checklist,
        load_opportunity_from_store,
        render_checklist_markdown,
    )
    from src.assist.profiles import load_profile

    profile = load_profile(args.profile, profiles_dir=args.profiles_dir, db_path=args.db)
    opp = load_opportunity_from_store(
        key_or_query=args.key or "",
        db_path=args.db,
        require_open=bool(args.open_only),
    )
    if opp is None:
        raise LookupError(f"No opportunity found matching key/query: {args.key!r}")

    checklist = build_application_checklist(opp, profile)
    markdown = render_checklist_markdown(checklist)
    written_path = _write_output(args.output, markdown)

    if args.json:
        payload = _to_serializable(checklist)
        if written_path and isinstance(payload, dict):
            payload["output_path"] = written_path
        _print_json(payload)
    else:
        print(markdown, end="" if markdown.endswith("\n") else "\n")
        if written_path:
            print(f"Checklist written to {written_path}")
    return 0


def _cmd_ics(args: argparse.Namespace) -> int:
    from src.assist.applier import export_ics_calendar

    reminder_days = _parse_reminder_days(args.days)
    items = _load_dated_opportunities_readonly(
        db_path=args.db,
        key_filter=args.key,
        limit=args.limit,
        include_expired=bool(getattr(args, "include_expired", False)),
    )
    output_path = args.output or None
    result = export_ics_calendar(
        items,
        output_path=output_path,
        reminder_days=reminder_days,
    )
    if args.json:
        serialized_result = _to_serializable(result)
        if output_path and isinstance(serialized_result, dict) and "ics_text" in serialized_result:
            ics_text = str(serialized_result.pop("ics_text") or "")
            serialized_result["ics_bytes"] = len(ics_text.encode("utf-8"))
        payload: dict[str, Any] = {
            "count": len(items),
            "output_path": str(output_path) if output_path else None,
            "reminder_days": list(reminder_days),
            "result": serialized_result,
        }
        _print_json(payload)
    else:
        print(
            f"Exported {len(items)} dated opportunity deadline(s) to {args.output} "
            f"(reminders: {','.join(str(d) for d in reminder_days)} days)"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.assist",
        description="Paper/SOP review, applicant profiles, application checklist, and deadline ICS CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_rubrics = sub.add_parser("rubrics", help="List available YAML review rubrics.")
    p_rubrics.add_argument("--rubrics-dir", default=None, help="Optional directory containing rubric YAML files.")
    p_rubrics.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_rubrics.set_defaults(func=_cmd_rubrics)

    p_review = sub.add_parser("review", help="Review an SOP/paper against a rubric and optional opportunity.")
    p_review.add_argument("--doc", default=None, help="Path to document file (pass '-' for stdin).")
    p_review.add_argument("--doc-text", default=None, help="Inline document text (pass '-' for stdin).")
    p_review.add_argument("--opp", default=None, help="Path to opportunity text file (pass '-' for stdin).")
    p_review.add_argument("--opp-text", default=None, help="Inline opportunity text (pass '-' for stdin).")
    p_review.add_argument("--key", default=None, help="Opportunity canonical_key or query in SQLite store.")
    p_review.add_argument("--db", default=None, help="Path to SQLite database.")
    p_review.add_argument("--rubric", default="sop_review", help="Rubric name or path (default: sop_review).")
    p_review.add_argument("--rubrics-dir", default=None, help="Optional directory containing rubric YAML files.")
    p_review.add_argument("--output", default=None, help="Optional Markdown report output path.")
    p_review.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_review.set_defaults(func=_cmd_review)

    p_profiles = sub.add_parser("profiles", help="List applicant profiles and optionally sync templates to SQLite.")
    p_profiles.add_argument("--profiles-dir", default=None, help="Optional directory containing profile YAML files.")
    p_profiles.add_argument("--db", default=None, help="Path to SQLite database.")
    p_profiles.add_argument(
        "--sync-store",
        action="store_true",
        help="Save template YAML profiles into SQLite profiles table.",
    )
    p_profiles.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_profiles.set_defaults(func=_cmd_profiles)

    p_checklist = sub.add_parser("checklist", help="Build a readiness checklist for an opportunity and profile.")
    p_checklist.add_argument(
        "--profile",
        default="physics_msc_template",
        help="Profile name, path, or DB ID (default: physics_msc_template).",
    )
    p_checklist.add_argument("--key", default=None, help="Optional opportunity canonical_key or query.")
    p_checklist.add_argument("--open-only", action="store_true", help="Restrict to open opportunities.")
    p_checklist.add_argument("--db", default=None, help="Path to SQLite database.")
    p_checklist.add_argument("--profiles-dir", default=None, help="Optional directory containing profile YAML files.")
    p_checklist.add_argument("--output", default=None, help="Optional Markdown output path.")
    p_checklist.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_checklist.set_defaults(func=_cmd_checklist)

    p_ics = sub.add_parser("ics", help="Export open dated opportunity deadlines to an ICS calendar file.")
    p_ics.add_argument("--db", default=None, help="Path to SQLite database.")
    p_ics.add_argument("--key", default=None, help="Optional canonical_key or substring filter.")
    p_ics.add_argument("--limit", type=int, default=25, help="Maximum opportunities to export (default: 25).")
    p_ics.add_argument("--days", default="14,7,1", help="Comma-separated reminder days (default: 14,7,1).")
    p_ics.add_argument(
        "--output",
        default="data/reports/deadlines.ics",
        help="Output ICS file path (default: data/reports/deadlines.ics).",
    )
    p_ics.add_argument(
        "--include-expired",
        action="store_true",
        help="Include past/expired dated deadlines (default: future/today only).",
    )
    p_ics.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_ics.set_defaults(func=_cmd_ics)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
