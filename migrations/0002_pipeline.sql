-- Pipeline support: aliases, soft delete, chunk metadata + full-text, usage detail.

ALTER TABLE documents ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS warnings JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS size_bytes BIGINT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS current_version_id UUID;

CREATE TABLE IF NOT EXISTS upload_aliases (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id),
    user_id     UUID NOT NULL REFERENCES users(id),
    filename    TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS page_count INT;

ALTER TABLE pages ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE pages ADD COLUMN IF NOT EXISTS is_scanned BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE pages ADD COLUMN IF NOT EXISTS warnings TEXT[] NOT NULL DEFAULT '{}';

ALTER TABLE tables_extracted ADD COLUMN IF NOT EXISTS title TEXT;
ALTER TABLE tables_extracted ADD COLUMN IF NOT EXISTS unit_hint TEXT;
ALTER TABLE tables_extracted ADD COLUMN IF NOT EXISTS header_rows INT NOT NULL DEFAULT 1;
ALTER TABLE tables_extracted ADD COLUMN IF NOT EXISTS markdown TEXT;
ALTER TABLE tables_extracted ADD COLUMN IF NOT EXISTS warnings TEXT[] NOT NULL DEFAULT '{}';

ALTER TABLE table_cells ADD COLUMN IF NOT EXISTS row_label TEXT;
ALTER TABLE table_cells ADD COLUMN IF NOT EXISTS is_header BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS version_id UUID REFERENCES document_versions(id);
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS page_no INT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'text';
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS bbox JSONB;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS seq INT NOT NULL DEFAULT 0;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS fts tsvector
    GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
CREATE INDEX IF NOT EXISTS idx_chunks_fts ON chunks USING GIN (fts);
CREATE INDEX IF NOT EXISTS idx_chunks_version_page ON chunks (version_id, page_no);
CREATE INDEX IF NOT EXISTS idx_chunks_block ON chunks (block_id);
CREATE INDEX IF NOT EXISTS idx_embreg_vector ON embedding_registry (vector_id);

ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS purpose TEXT;
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'ok';
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS version_id UUID;

ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS refused BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS meta JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS title TEXT;
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS document_ids UUID[] NOT NULL DEFAULT '{}';
ALTER TABLE claims ADD COLUMN IF NOT EXISTS verification_reason TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS computed_value TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS position INT NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_checkpoints_state ON job_checkpoints (state, lease_expires_at);
CREATE INDEX IF NOT EXISTS idx_pages_version ON pages (version_id);
