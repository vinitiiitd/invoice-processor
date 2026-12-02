BEGIN;
ALTER TABLE audit_logs ALTER COLUMN invoice_id DROP NOT NULL;
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS request_id UUID;
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS event_id VARCHAR(200);
CREATE UNIQUE INDEX IF NOT EXISTS audit_logs_event_id_key ON audit_logs(event_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_request_created ON audit_logs(request_id, created_at);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='audit_subject_required'
                   AND conrelid='audit_logs'::regclass) THEN
        ALTER TABLE audit_logs ADD CONSTRAINT audit_subject_required
            CHECK (invoice_id IS NOT NULL OR request_id IS NOT NULL);
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS workflow_notifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID NOT NULL REFERENCES invoice_requests(request_id),
    revision INTEGER NOT NULL CHECK (revision > 0),
    status VARCHAR(30) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_workflow_notification UNIQUE (request_id, revision, status)
);
COMMIT;
