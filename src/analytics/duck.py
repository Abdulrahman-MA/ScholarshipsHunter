"""In-memory DuckDB analytical marts querying the Parquet lake."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import duckdb

from .build_marts import ANALYTICAL_TABLES, resolve_lake_dir


def _connect_with_views(
    lake_dir: str | Path | None = None,
) -> tuple[duckdb.DuckDBPyConnection, set[str]]:
    """Open an in-memory DuckDB connection with views registered over Parquet lake files."""
    resolved = resolve_lake_dir(lake_dir)
    opp_path = resolved / "opportunities.parquet"
    if not opp_path.exists():
        raise FileNotFoundError(
            f"Parquet lake not found at {opp_path}. Run `python -m src.analytics build` first."
        )

    con = duckdb.connect(":memory:")
    available: set[str] = set()
    try:
        for table_name in ANALYTICAL_TABLES:
            parquet_path = resolved / f"{table_name}.parquet"
            if parquet_path.exists():
                escaped = parquet_path.resolve().as_posix().replace("'", "''")
                con.execute(
                    f"CREATE OR REPLACE VIEW {table_name} AS SELECT * FROM read_parquet('{escaped}')"
                )
                available.add(table_name)
    except Exception:
        con.close()
        raise
    return con, available


def _normalize_value(val: Any) -> Any:
    if isinstance(val, list):
        return [_normalize_value(v) for v in val]
    return val


def _fetchall_dicts(
    con: duckdb.DuckDBPyConnection,
    query: str,
    params: list[Any] | tuple[Any, ...] | None = None,
) -> list[dict[str, Any]]:
    cur = con.execute(query, params or [])
    cols = [desc[0] for desc in cur.description]
    rows = cur.fetchall()
    return [
        {col: _normalize_value(val) for col, val in zip(cols, row)}
        for row in rows
    ]


def mart_source_funnel(lake_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Aggregate per-source volume, active/archived counts, scores, and done/applied yield."""
    con, _ = _connect_with_views(lake_dir)
    with con:
        return _fetchall_dicts(
            con,
            """
            SELECT
                COALESCE(NULLIF(TRIM(web_source), ''), 'Unknown') AS source,
                CAST(COUNT(*) AS BIGINT) AS total_opportunities,
                CAST(SUM(CASE WHEN COALESCE(archived, 0) = 0 THEN 1 ELSE 0 END) AS BIGINT) AS active_count,
                CAST(SUM(CASE WHEN COALESCE(archived, 0) = 1 THEN 1 ELSE 0 END) AS BIGINT) AS archived_count,
                ROUND(AVG(CAST(match_score AS DOUBLE)), 2) AS avg_score,
                CAST(SUM(CASE WHEN match_score IS NOT NULL AND match_score >= 70 THEN 1 ELSE 0 END) AS BIGINT) AS qualified_count,
                CAST(SUM(CASE WHEN LOWER(TRIM(COALESCE(status, ''))) IN ('done', 'applied', 'completed', 'submitted') THEN 1 ELSE 0 END) AS BIGINT) AS done_applied_count
            FROM opportunities
            GROUP BY 1
            ORDER BY total_opportunities DESC, qualified_count DESC, source ASC
            """,
        )


def mart_score_distribution(lake_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Bucket scored opportunities into score brackets ordered descending."""
    con, _ = _connect_with_views(lake_dir)
    with con:
        return _fetchall_dicts(
            con,
            """
            SELECT
                CASE
                    WHEN match_score >= 90 THEN '90-100'
                    WHEN match_score >= 80 THEN '80-89'
                    WHEN match_score >= 70 THEN '70-79'
                    WHEN match_score >= 60 THEN '60-69'
                    WHEN match_score >= 50 THEN '50-59'
                    ELSE '<50'
                END AS bucket,
                CAST(COUNT(*) AS BIGINT) AS count,
                CAST(SUM(CASE WHEN COALESCE(archived, 0) = 0 THEN 1 ELSE 0 END) AS BIGINT) AS active_count,
                CAST(SUM(CASE WHEN COALESCE(archived, 0) = 1 THEN 1 ELSE 0 END) AS BIGINT) AS archived_count,
                ROUND(AVG(CAST(match_score AS DOUBLE)), 2) AS avg_score
            FROM opportunities
            WHERE match_score IS NOT NULL
            GROUP BY 1
            ORDER BY
                CASE bucket
                    WHEN '90-100' THEN 1
                    WHEN '80-89' THEN 2
                    WHEN '70-79' THEN 3
                    WHEN '60-69' THEN 4
                    WHEN '50-59' THEN 5
                    ELSE 6
                END ASC
            """,
        )


def mart_deadline_calendar(
    lake_dir: str | Path | None = None,
    today: str | None = None,
) -> list[dict[str, Any]]:
    """Bucket active non-archived opportunities by normalized deadline urgency."""
    ref_date = dt.date.fromisoformat(today) if today else dt.date.today()
    ref_iso = ref_date.isoformat()

    con, _ = _connect_with_views(lake_dir)
    with con:
        return _fetchall_dicts(
            con,
            """
            WITH base AS (
                SELECT
                    TRIM(COALESCE(title, '')) AS title,
                    TRIM(COALESCE(deadline, '')) AS deadline_raw,
                    match_score,
                    CASE
                        WHEN regexp_matches(TRIM(COALESCE(deadline, '')), '^\\d{4}-\\d{2}-\\d{2}$')
                        THEN TRY_CAST(TRIM(deadline) AS DATE)
                        ELSE NULL
                    END AS parsed_date
                FROM opportunities
                WHERE COALESCE(archived, 0) = 0
            ),
            classified AS (
                SELECT
                    title,
                    match_score,
                    parsed_date,
                    CASE
                        WHEN parsed_date IS NOT NULL AND parsed_date < CAST(? AS DATE) THEN 'overdue'
                        WHEN parsed_date IS NOT NULL AND date_diff('day', CAST(? AS DATE), parsed_date) BETWEEN 0 AND 7 THEN 'due_7d'
                        WHEN parsed_date IS NOT NULL AND date_diff('day', CAST(? AS DATE), parsed_date) BETWEEN 8 AND 30 THEN 'due_30d'
                        WHEN parsed_date IS NOT NULL AND date_diff('day', CAST(? AS DATE), parsed_date) > 30 THEN 'due_later'
                        WHEN LOWER(deadline_raw) = 'rolling' THEN 'rolling'
                        ELSE 'unparsed'
                    END AS bucket
                FROM base
            )
            SELECT
                bucket,
                CAST(COUNT(*) AS BIGINT) AS count,
                COALESCE(
                    list_slice(
                        list(title ORDER BY match_score DESC NULLS LAST, parsed_date ASC NULLS LAST, title ASC)
                            FILTER (WHERE title != ''),
                        1,
                        5
                    ),
                    []
                ) AS sample_programs
            FROM classified
            GROUP BY bucket
            ORDER BY
                CASE bucket
                    WHEN 'overdue' THEN 1
                    WHEN 'due_7d' THEN 2
                    WHEN 'due_30d' THEN 3
                    WHEN 'due_later' THEN 4
                    WHEN 'rolling' THEN 5
                    ELSE 6
                END ASC
            """,
            [ref_iso, ref_iso, ref_iso, ref_iso],
        )


def mart_dup_rate(lake_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Report per-source opportunity, observation, suppression, and queue stats."""
    con, available = _connect_with_views(lake_dir)
    with con:
        src_map_sql = (
            """
            SELECT
                LOWER(TRIM(key)) AS lk,
                LOWER(TRIM(name)) AS ln,
                COALESCE(NULLIF(TRIM(name), ''), TRIM(key)) AS canonical_name
            FROM sources
            """
            if "sources" in available
            else "SELECT '' AS lk, '' AS ln, '' AS canonical_name WHERE 1=0"
        )
        obs_sql = (
            """
            SELECT
                TRIM(COALESCE(o.canonical_key, '')) AS canonical_key,
                COALESCE(
                    NULLIF(TRIM(s.canonical_name), ''),
                    NULLIF(TRIM(o.source_name), ''),
                    NULLIF(TRIM(o.source_key), ''),
                    'Unknown'
                ) AS source
            FROM source_observations o
            LEFT JOIN src_map s
                ON LOWER(TRIM(COALESCE(o.source_key, ''))) = s.lk
                OR (TRIM(COALESCE(o.source_name, '')) != '' AND LOWER(TRIM(o.source_name)) = s.ln)
            """
            if "source_observations" in available
            else "SELECT '' AS canonical_key, '' AS source WHERE 1=0"
        )
        queue_sql = (
            """
            SELECT
                TRIM(COALESCE(q.canonical_key, '')) AS canonical_key,
                LOWER(TRIM(COALESCE(q.status, ''))) AS status,
                COALESCE(
                    NULLIF(TRIM(s.canonical_name), ''),
                    NULLIF(TRIM(q.source), ''),
                    'Unknown'
                ) AS source
            FROM ingest_queue q
            LEFT JOIN src_map s
                ON LOWER(TRIM(COALESCE(q.source, ''))) = s.lk
                OR LOWER(TRIM(COALESCE(q.source, ''))) = s.ln
            """
            if "ingest_queue" in available
            else "SELECT '' AS canonical_key, '' AS status, '' AS source WHERE 1=0"
        )
        sup_sql = (
            """
            SELECT
                TRIM(COALESCE(hash, '')) AS hash,
                TRIM(COALESCE(canonical_key, '')) AS canonical_key
            FROM suppressed_hashes
            """
            if "suppressed_hashes" in available
            else "SELECT '' AS hash, '' AS canonical_key WHERE 1=0"
        )

        return _fetchall_dicts(
            con,
            f"""
            WITH src_map AS (
                {src_map_sql}
            ),
            opp_norm AS (
                SELECT
                    TRIM(COALESCE(o.canonical_key, '')) AS canonical_key,
                    COALESCE(
                        NULLIF(TRIM(s.canonical_name), ''),
                        NULLIF(TRIM(o.web_source), ''),
                        'Unknown'
                    ) AS source
                FROM opportunities o
                LEFT JOIN src_map s
                    ON LOWER(TRIM(COALESCE(o.web_source, ''))) = s.lk
                    OR LOWER(TRIM(COALESCE(o.web_source, ''))) = s.ln
            ),
            obs_norm AS (
                {obs_sql}
            ),
            q_norm AS (
                {queue_sql}
            ),
            sup_raw AS (
                {sup_sql}
            ),
            key_sources AS (
                SELECT DISTINCT canonical_key, source
                FROM (
                    SELECT canonical_key, source FROM opp_norm
                    UNION ALL
                    SELECT canonical_key, source FROM obs_norm
                    UNION ALL
                    SELECT canonical_key, source FROM q_norm
                ) all_keys
                WHERE canonical_key != ''
            ),
            opp_agg AS (
                SELECT source, CAST(COUNT(*) AS BIGINT) AS opportunity_count
                FROM opp_norm
                GROUP BY source
            ),
            obs_agg AS (
                SELECT source, CAST(COUNT(*) AS BIGINT) AS observation_count
                FROM obs_norm
                GROUP BY source
            ),
            q_agg AS (
                SELECT
                    source,
                    CAST(COUNT(*) AS BIGINT) AS queue_total,
                    CAST(SUM(CASE WHEN LOWER(COALESCE(status, '')) IN ('done', 'acked') THEN 1 ELSE 0 END) AS BIGINT) AS queue_done,
                    CAST(SUM(CASE WHEN status IN ('failed', 'dead') THEN 1 ELSE 0 END) AS BIGINT) AS queue_failed
                FROM q_norm
                GROUP BY source
            ),
            sup_agg AS (
                SELECT
                    COALESCE(ks.source, 'Unknown') AS source,
                    CAST(COUNT(DISTINCT sh.hash) AS BIGINT) AS suppressed_count
                FROM sup_raw sh
                LEFT JOIN key_sources ks
                    ON sh.canonical_key != '' AND sh.canonical_key = ks.canonical_key
                GROUP BY 1
            ),
            all_sources AS (
                SELECT source FROM opp_agg
                UNION
                SELECT source FROM obs_agg
                UNION
                SELECT source FROM q_agg
                UNION
                SELECT source FROM sup_agg
            )
            SELECT
                s.source,
                CAST(COALESCE(o.opportunity_count, 0) AS BIGINT) AS opportunity_count,
                CAST(COALESCE(obs.observation_count, 0) AS BIGINT) AS observation_count,
                CAST(COALESCE(sup.suppressed_count, 0) AS BIGINT) AS suppressed_count,
                CAST(COALESCE(q.queue_total, 0) AS BIGINT) AS queue_total,
                CAST(COALESCE(q.queue_done, 0) AS BIGINT) AS queue_done,
                CAST(COALESCE(q.queue_failed, 0) AS BIGINT) AS queue_failed
            FROM all_sources s
            LEFT JOIN opp_agg o ON o.source = s.source
            LEFT JOIN obs_agg obs ON obs.source = s.source
            LEFT JOIN sup_agg sup ON sup.source = s.source
            LEFT JOIN q_agg q ON q.source = s.source
            ORDER BY observation_count DESC, queue_total DESC, opportunity_count DESC, s.source ASC
            """,
        )
