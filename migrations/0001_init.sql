-- DocuMind AI — initial schema
-- Core entities: tenancy, documents/versions, pages/blocks, tables/cells,
-- chunk/embedding registry, jobs/checkpoints/outbox, chat/citations, usage/audit.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ===== Tenancy & documents =====

CREATE TABLE tenants (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name            TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'member',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    owner_id        UUID NOT NULL REFERENCES users(id),
    original_filename TEXT NOT NULL,
    file_hash       TEXT NOT NULL,           -- SHA-256 of original bytes
    pipeline_version TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued','running','ready','ready_with_warnings','failed','cancelled')),
    page_count      INT,
    reuse_count     INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, file_hash, pipeline_version)
);

CREATE TABLE document_versions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id),
    version_no      INT NOT NULL,
    object_key      TEXT NOT NULL,           -- MinIO key for the original PDF
    checksum        TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, version_no)
);

CREATE TABLE document_acl (
    document_id     UUID NOT NULL REFERENCES documents(id),
    user_id         UUID NOT NULL REFERENCES users(id),
    permission      TEXT NOT NULL DEFAULT 'read',
    granted_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, user_id)
);

-- ===== Pages & blocks =====

CREATE TABLE pages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id      UUID NOT NULL REFERENCES document_versions(id),
    page_no         INT NOT NULL,            -- 1-based
    width           NUMERIC,
    height          NUMERIC,
    rotation        INT NOT NULL DEFAULT 0,
    has_native_text BOOLEAN NOT NULL DEFAULT true,
    ocr_confidence  NUMERIC,
    UNIQUE (version_id, page_no)
);

CREATE TABLE blocks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    page_id         UUID NOT NULL REFERENCES pages(id),
    block_type      TEXT NOT NULL CHECK (block_type IN ('text','table','figure','ocr_text')),
    bbox            JSONB NOT NULL,          -- [x0,y0,x1,y1] in page coordinate space
    raw_content     TEXT,
    confidence      NUMERIC,
    parser_version  TEXT,
    warnings        TEXT[],
    order_in_page   INT NOT NULL DEFAULT 0
);

CREATE TABLE tables_extracted (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    block_id        UUID NOT NULL REFERENCES blocks(id),
    logical_table_id TEXT NOT NULL,          -- shared across blocks for tables spanning pages
    row_count       INT,
    col_count       INT,
    continuation_of UUID REFERENCES tables_extracted(id)
);

CREATE TABLE table_cells (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    table_id        UUID NOT NULL REFERENCES tables_extracted(id),
    row_idx         INT NOT NULL,
    col_idx         INT NOT NULL,
    header_text     TEXT,
    raw_value       TEXT,
    numeric_value    NUMERIC,
    unit            TEXT,
    currency        TEXT,
    bbox            JSONB
);

-- ===== Chunks & embedding registry =====

CREATE TABLE chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    block_id        UUID NOT NULL REFERENCES blocks(id),
    text            TEXT NOT NULL,
    token_count     INT,
    content_hash    TEXT NOT NULL
);

CREATE TABLE embedding_registry (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    content_hash    TEXT NOT NULL,
    model_revision  TEXT NOT NULL,
    preprocessing_version TEXT NOT NULL,
    dimension       INT NOT NULL,
    collection      TEXT NOT NULL,
    vector_id       TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','indexed','orphaned')),
    reuse_count     INT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, content_hash, model_revision, preprocessing_version)
);

CREATE TABLE chunk_embeddings (
    chunk_id        UUID NOT NULL REFERENCES chunks(id),
    embedding_id    UUID NOT NULL REFERENCES embedding_registry(id),
    PRIMARY KEY (chunk_id, embedding_id)
);

-- ===== Jobs, checkpoints, outbox =====

CREATE TABLE jobs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id      UUID NOT NULL REFERENCES document_versions(id),
    status          TEXT NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued','running','ready','ready_with_warnings','failed','cancelled')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE job_checkpoints (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          UUID NOT NULL REFERENCES jobs(id),
    page_no         INT,
    stage           TEXT NOT NULL,           -- e.g. 'layout','text','table','ocr','figure','index'
    pipeline_version TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'pending'
                    CHECK (state IN ('pending','running','succeeded','skipped','retry_wait','failed')),
    attempt         INT NOT NULL DEFAULT 0,
    lease_owner     TEXT,
    lease_expires_at TIMESTAMPTZ,
    artifact_key    TEXT,
    artifact_checksum TEXT,
    error_code      TEXT,
    error_detail    TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, page_no, stage, pipeline_version)
);

CREATE TABLE outbox_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          UUID REFERENCES jobs(id),
    event_type      TEXT NOT NULL,
    payload         JSONB NOT NULL,
    published       BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE failed_task_registry (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          UUID NOT NULL REFERENCES jobs(id),
    checkpoint_id   UUID REFERENCES job_checkpoints(id),
    reason          TEXT NOT NULL,
    attempts        INT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);

-- ===== Chat, claims, citations =====

CREATE TABLE chat_sessions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    user_id         UUID NOT NULL REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE chat_messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id      UUID NOT NULL REFERENCES chat_sessions(id),
    role            TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE claims (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id      UUID NOT NULL REFERENCES chat_messages(id),
    claim_text      TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','verified','unsupported','refused')),
    formula         TEXT
);

CREATE TABLE citations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id        UUID NOT NULL REFERENCES claims(id),
    document_version_id UUID NOT NULL REFERENCES document_versions(id),
    page_no         INT NOT NULL,
    block_id        UUID REFERENCES blocks(id),
    table_cell_id   UUID REFERENCES table_cells(id),
    bbox            JSONB,
    evidence_text   TEXT,
    source_checksum TEXT
);

-- ===== Usage, audit, evaluation =====

CREATE TABLE usage_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    trace_id        TEXT,
    job_id          UUID REFERENCES jobs(id),
    session_id      UUID REFERENCES chat_sessions(id),
    provider        TEXT,
    model           TEXT,
    tokens_in       INT,
    tokens_out      INT,
    latency_ms      INT,
    cost_usd        NUMERIC,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL REFERENCES tenants(id),
    user_id         UUID REFERENCES users(id),
    action          TEXT NOT NULL,
    target_type     TEXT,
    target_id       UUID,
    detail          JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE eval_runs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    label           TEXT NOT NULL,
    framework       TEXT NOT NULL CHECK (framework IN ('ragas','deepeval','pytest')),
    config_hash     TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE TABLE eval_scores (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          UUID NOT NULL REFERENCES eval_runs(id),
    case_id         TEXT NOT NULL,
    category        TEXT,
    metric          TEXT NOT NULL,
    score           NUMERIC,
    passed          BOOLEAN,
    reason          TEXT
);

-- ===== Indexes =====

CREATE INDEX idx_documents_tenant_status ON documents (tenant_id, status);
CREATE INDEX idx_pages_version_pageno ON pages (version_id, page_no);
CREATE INDEX idx_blocks_page ON blocks (page_id);
CREATE INDEX idx_table_cells_table ON table_cells (table_id);
CREATE INDEX idx_table_cells_numeric ON table_cells (numeric_value);
CREATE INDEX idx_checkpoints_job_state ON job_checkpoints (job_id, state);
CREATE INDEX idx_outbox_unpublished ON outbox_events (published) WHERE published = false;
CREATE INDEX idx_citations_claim ON citations (claim_id);
CREATE INDEX idx_usage_tenant_created ON usage_events (tenant_id, created_at);
