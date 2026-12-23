-- 逻辑关联由导入和服务层核查。数据库约束负责唯一性。
CREATE TABLE connectors (
    connector_id TEXT PRIMARY KEY NOT NULL, platform TEXT NOT NULL UNIQUE,
    collection_mode TEXT NOT NULL, enabled INTEGER NOT NULL, seed_json TEXT NOT NULL
);
CREATE TABLE assets (
    asset_id TEXT PRIMARY KEY NOT NULL, asset_type TEXT NOT NULL,
    asset_name TEXT NOT NULL, brand_id TEXT NOT NULL, tenant_id TEXT NOT NULL,
    seed_json TEXT NOT NULL
);
CREATE TABLE intents (
    intent_id TEXT PRIMARY KEY NOT NULL, asset_id TEXT NOT NULL,
    intent_type TEXT NOT NULL, question TEXT NOT NULL, seed_json TEXT NOT NULL
);
CREATE TABLE expected_tasks (
    task_key TEXT PRIMARY KEY NOT NULL, asset_id TEXT NOT NULL,
    brand_id TEXT NOT NULL, tenant_id TEXT NOT NULL, intent_id TEXT NOT NULL,
    platform TEXT NOT NULL, business_date TEXT NOT NULL, question TEXT NOT NULL,
    analysis_due_at TEXT NOT NULL, seed_json TEXT NOT NULL,
    UNIQUE (asset_id, platform, business_date)
);
CREATE TABLE task_attempts (
    attempt_id TEXT PRIMARY KEY NOT NULL, task_key TEXT NOT NULL,
    origin TEXT NOT NULL, action TEXT NOT NULL, state TEXT NOT NULL, stage TEXT,
    queued_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, attempt_no INTEGER,
    capture_id TEXT, finding_id TEXT, model_mode TEXT, error_code TEXT, error_message TEXT,
    before_state TEXT, seed_json TEXT
);
-- 限制运行时活动尝试。种子历史保留重复、排队和卡住记录用于巡检。
CREATE UNIQUE INDEX one_active_attempt ON task_attempts(task_key)
    WHERE origin = 'runtime' AND state IN ('queued', 'running');
CREATE INDEX attempts_by_task ON task_attempts(task_key, queued_at);
CREATE TABLE collection_records (
    capture_id TEXT PRIMARY KEY NOT NULL, task_key TEXT NOT NULL, attempt_id TEXT,
    raw_answer TEXT, source_url TEXT, captured_at TEXT NOT NULL,
    payload_valid INTEGER NOT NULL, seed_json TEXT
);
CREATE INDEX captures_by_task ON collection_records(task_key, captured_at);
-- 同一次运行时尝试最多产生一个结果。effective_at 为空的结果仅供查证。
CREATE TABLE analysis_results (
    result_id TEXT PRIMARY KEY NOT NULL, task_key TEXT NOT NULL, capture_id TEXT NOT NULL,
    attempt_id TEXT UNIQUE, model_mode TEXT NOT NULL, model_name TEXT NOT NULL,
    output_json TEXT NOT NULL, analyzed_at TEXT NOT NULL, result_version INTEGER NOT NULL,
    validation_code TEXT, effective_at TEXT, seed_json TEXT
);
CREATE INDEX results_by_task ON analysis_results(task_key, effective_at);
CREATE TABLE recovery_fixtures (
    task_key TEXT PRIMARY KEY NOT NULL, raw_answer TEXT, source_url TEXT, seed_json TEXT NOT NULL
);
CREATE TABLE metric_snapshots (
    brand_id TEXT NOT NULL, platform TEXT NOT NULL, business_date TEXT NOT NULL,
    generated_at TEXT NOT NULL, expected_tasks INTEGER NOT NULL, reported_completed INTEGER NOT NULL,
    reported_mention_rate REAL, seed_json TEXT NOT NULL,
    PRIMARY KEY (brand_id, platform, business_date, generated_at)
);
-- 记录巡检业务基准及实际运行时间，发现表保留当时的判定和证据。
CREATE TABLE audit_runs (
    audit_id TEXT PRIMARY KEY NOT NULL, as_of TEXT NOT NULL, created_at TEXT NOT NULL,
    filters_json TEXT NOT NULL
);
CREATE TABLE audit_findings (
    finding_id TEXT PRIMARY KEY NOT NULL, audit_id TEXT NOT NULL, task_key TEXT,
    category TEXT NOT NULL, message TEXT NOT NULL, evidence_json TEXT NOT NULL,
    issue_at TEXT, due_at TEXT
);
CREATE INDEX findings_by_audit ON audit_findings(audit_id);
