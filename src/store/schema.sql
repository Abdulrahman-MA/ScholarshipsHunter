-- Canonical SQLite WAL schema for ScholarshipsHunter.
-- Designed to be idempotent and compatible with existing tables in data/processed_history.db.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    opp_type TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT 'Unspecified',
    funding TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    canonical_url TEXT NOT NULL DEFAULT '',
    action_items TEXT NOT NULL DEFAULT '',
    institution TEXT NOT NULL DEFAULT '',
    scraped_date TEXT NOT NULL DEFAULT '',
    web_source TEXT NOT NULL DEFAULT '',
    match_score INTEGER,
    ai_rationale TEXT NOT NULL DEFAULT '',
    deep_checked TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Active',
    archived INTEGER NOT NULL DEFAULT 0,
    raw_hash TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL,
    evaluator TEXT NOT NULL,
    match_score INTEGER,
    category TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT '',
    funding TEXT NOT NULL DEFAULT '',
    ai_rationale TEXT NOT NULL DEFAULT '',
    action_items TEXT NOT NULL DEFAULT '',
    raw_hash TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '{}',
    model_name TEXT NOT NULL DEFAULT '',
    evaluated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT UNIQUE NOT NULL,
    item_hash TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    canonical_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    leased_by TEXT,
    leased_at TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS processed_hashes (
    hash TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'processed',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS suppressed_hashes (
    hash TEXT PRIMARY KEY,
    canonical_key TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sources (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    origin_type TEXT NOT NULL DEFAULT 'aggregator_portal',
    mode TEXT NOT NULL DEFAULT 'wp_rest',
    base_url TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    is_aggregator_host INTEGER NOT NULL DEFAULT 0,
    overlap_rate REAL,
    duplicate_of TEXT,
    unique_qualified_yield INTEGER,
    median_lag_days REAL,
    notes TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL,
    source_key TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    official_url TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    UNIQUE(canonical_key, source_key)
);

CREATE TABLE IF NOT EXISTS raw_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL,
    source_key TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    profile_text TEXT NOT NULL,
    constraints_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL,
    applied_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_opportunities_archived ON opportunities (archived, status);
CREATE INDEX IF NOT EXISTS idx_opp_score ON opportunities (match_score);
CREATE INDEX IF NOT EXISTS idx_opp_source ON opportunities (web_source);
CREATE INDEX IF NOT EXISTS idx_opp_deadline ON opportunities (deadline);
CREATE INDEX IF NOT EXISTS idx_evaluations_key ON evaluations (canonical_key, evaluated_at);
CREATE INDEX IF NOT EXISTS idx_queue_status_lease ON ingest_queue (status, lease_expires_at, leased_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_queue_item_hash ON ingest_queue (item_hash) WHERE item_hash != '';
CREATE INDEX IF NOT EXISTS idx_source_obs_source ON source_observations (source_key, observed_at);
CREATE INDEX IF NOT EXISTS idx_source_obs_key ON source_observations (canonical_key);
CREATE INDEX IF NOT EXISTS idx_raw_docs_key ON raw_documents (canonical_key);
