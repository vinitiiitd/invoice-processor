BEGIN;
CREATE TABLE IF NOT EXISTS approved_vendor_overrides (
    vendor_id UUID PRIMARY KEY,
    name_key TEXT NOT NULL UNIQUE,
    policy JSONB NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_requests_completed_hash ON invoice_requests(file_hash)
    WHERE status = 'COMPLETED';
COMMIT;
