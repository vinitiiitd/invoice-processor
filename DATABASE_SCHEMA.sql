BEGIN;
CREATE FUNCTION normalize_invoice_number(value TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT regexp_replace(upper(value COLLATE "C"), '[^A-Z0-9]', '', 'g');
$$;
-- ============================================================
-- Invoice Processor Database Schema
-- ============================================================
-- PostgreSQL 14+, fresh database only.
-- Run: psql -v ON_ERROR_STOP=1 -d invoice_processor -f DATABASE_SCHEMA.sql
-- ============================================================

-- UUID generation is built into PostgreSQL 14+; no extensions required.


-- ============================================================
-- 1. INVOICES TABLE
-- ============================================================
CREATE TABLE invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID UNIQUE NOT NULL CHECK (substring(request_id::text, 15, 1) = '4'),                    -- Idempotency key from client
    file_hash TEXT NOT NULL CHECK (file_hash ~ '^[0-9a-f]{64}$'),                        -- SHA256 of uploaded file
    vendor_id UUID NOT NULL,                            -- FK to vendors (future)
    normalized_invoice_number TEXT GENERATED ALWAYS AS (normalize_invoice_number(invoice_number)) STORED,    -- Uppercase, alphanumeric only
    invoice_number VARCHAR(100) NOT NULL,               -- Original as extracted
    invoice_date DATE NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),            -- ISO 4217
    subtotal NUMERIC(19,4) NOT NULL CHECK (subtotal >= 0),
    tax NUMERIC(19,4) NOT NULL DEFAULT 0 CHECK (tax >= 0),
    total NUMERIC(19,4) NOT NULL CHECK (total >= 0),
    po_number VARCHAR(50),                              -- Optional PO reference
    status VARCHAR(30) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','APPROVED_WITH_NOTES','NEEDS_REVIEW','REJECTED','REJECTED_DUPLICATE')),      -- PENDING, APPROVED, APPROVED_WITH_NOTES, NEEDS_REVIEW, REJECTED, REJECTED_DUPLICATE
    extraction_confidence NUMERIC(4,3) CHECK (extraction_confidence BETWEEN 0 AND 1),
    extraction_method VARCHAR(40) CHECK (extraction_method IN ('pdfplumber','pdfplumber+tesseract','pdfplumber+tesseract+llm','llm_fallback_timeout')),                      -- pdfplumber, pdfplumber+tesseract, pdfplumber+tesseract+llm
    business_validation_passed BOOLEAN NOT NULL DEFAULT FALSE,
    requires_review BOOLEAN NOT NULL DEFAULT FALSE,
    escalation_path TEXT,
    decision_reasons JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(decision_reasons) = 'array'),
    line_items JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(line_items) = 'array'),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Business key constraint: one invoice per vendor per normalized number
    CONSTRAINT uq_vendor_invoice UNIQUE (vendor_id, normalized_invoice_number),
    CHECK (normalized_invoice_number <> '')
);

-- Indexes for invoices
CREATE INDEX idx_invoices_vendor_id ON invoices(vendor_id);
CREATE INDEX idx_invoices_status ON invoices(status);
CREATE INDEX idx_invoices_invoice_date ON invoices(invoice_date);
CREATE INDEX idx_invoices_po_number ON invoices(po_number);
CREATE INDEX idx_invoices_request_id ON invoices(request_id);
CREATE INDEX idx_invoices_file_hash ON invoices(file_hash);

-- ============================================================
-- 2. PURCHASE_ORDERS TABLE
-- ============================================================
CREATE TABLE purchase_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    po_number VARCHAR(50) UNIQUE NOT NULL,
    vendor_id UUID NOT NULL,
    vendor_name VARCHAR(200) NOT NULL,
    currency CHAR(3) NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),
    status VARCHAR(30) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','PARTIALLY_INVOICED','FULLY_INVOICED','CLOSED')),         -- OPEN, PARTIALLY_INVOICED, FULLY_INVOICED, CLOSED
    amount_authorized NUMERIC(19,4) NOT NULL CHECK (amount_authorized > 0),
    amount_invoiced_to_date NUMERIC(19,4) NOT NULL DEFAULT 0 CHECK (amount_invoiced_to_date >= 0),
    tolerance_pct NUMERIC(5,2) NOT NULL DEFAULT 2.00 CHECK (tolerance_pct >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for purchase_orders
CREATE INDEX idx_purchase_orders_vendor_id ON purchase_orders(vendor_id);
CREATE INDEX idx_purchase_orders_status ON purchase_orders(status);

-- ============================================================
-- 3. PO_LINE_ITEMS TABLE
-- ============================================================
CREATE TABLE po_line_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    po_id UUID NOT NULL REFERENCES purchase_orders(id) ON DELETE RESTRICT,
    line_num INTEGER NOT NULL CHECK (line_num > 0),
    description VARCHAR(500) NOT NULL,
    qty_ordered NUMERIC(19,4) NOT NULL CHECK (qty_ordered > 0),
    unit_price NUMERIC(19,4) NOT NULL CHECK (unit_price >= 0),
    qty_received NUMERIC(19,4) NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    qty_invoiced NUMERIC(19,4) NOT NULL DEFAULT 0 CHECK (qty_invoiced >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_po_line UNIQUE (po_id, line_num)
);

-- Indexes for po_line_items
CREATE INDEX idx_po_line_items_po_id ON po_line_items(po_id);

-- ============================================================
-- 4. GOODS_RECEIPTS TABLE
-- ============================================================
CREATE TABLE goods_receipts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    gr_number VARCHAR(50) UNIQUE NOT NULL,
    po_id UUID NOT NULL REFERENCES purchase_orders(id) ON DELETE RESTRICT,
    received_date DATE NOT NULL,
    line_items JSONB NOT NULL CHECK (jsonb_typeof(line_items) = 'array'),                          -- Array of {line_num, qty_received, notes}
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for goods_receipts
CREATE INDEX idx_goods_receipts_po_id ON goods_receipts(po_id);
CREATE INDEX idx_goods_receipts_received_date ON goods_receipts(received_date);

-- ============================================================
-- 5. AUDIT_LOGS TABLE
-- ============================================================
CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
    request_id UUID,
    event_id VARCHAR(200) UNIQUE,
    stage VARCHAR(50) NOT NULL,                         -- EXTRACT, VALIDATE, DUPLICATE_CHECK, MATCH_DECIDE, REVIEW, REVALIDATE
    action VARCHAR(50) NOT NULL,                        -- INSERT, UPDATE, DECISION, CORRECTION
    before_json JSONB,                                  -- State before change
    after_json JSONB,                                   -- State after change
    user_id VARCHAR(100),                               -- System or human reviewer
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT audit_subject_required CHECK (invoice_id IS NOT NULL OR request_id IS NOT NULL)
);

-- Indexes for audit_logs
CREATE INDEX idx_audit_logs_invoice_id ON audit_logs(invoice_id);
CREATE INDEX idx_audit_logs_invoice_created ON audit_logs(invoice_id, created_at);
CREATE INDEX idx_audit_logs_stage ON audit_logs(stage);
CREATE INDEX idx_audit_logs_request_created ON audit_logs(request_id, created_at);

-- ============================================================
-- 6. TOLERANCE_POLICIES TABLE
-- ============================================================
CREATE TABLE tolerance_policies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tier VARCHAR(30) NOT NULL UNIQUE CHECK (tier IN ('EXACT','MINOR','MODERATE','MAJOR')),                   -- EXACT, MINOR, MODERATE, MAJOR
    min_deviation_pct NUMERIC NOT NULL CHECK (min_deviation_pct >= 0),
    max_deviation_pct NUMERIC CHECK (max_deviation_pct >= min_deviation_pct),
    decision VARCHAR(30) NOT NULL CHECK (decision IN ('APPROVED','APPROVED_WITH_NOTES','NEEDS_REVIEW','REJECTED')),                      -- APPROVED, APPROVED_WITH_NOTES, NEEDS_REVIEW, REJECTED
    requires_review BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed continuous tiers: EXACT clamps negative deviation to zero; all other
-- lower bounds are exclusive and upper bounds inclusive. Never round before lookup.
INSERT INTO tolerance_policies (tier, min_deviation_pct, max_deviation_pct, decision, requires_review) VALUES
    ('EXACT', 0.00, 0.00, 'APPROVED', FALSE),
    ('MINOR', 0.00, 2.00, 'APPROVED_WITH_NOTES', FALSE),
    ('MODERATE', 2.00, 5.00, 'NEEDS_REVIEW', TRUE),
    ('MAJOR', 5.00, NULL, 'REJECTED', TRUE);

-- ============================================================
-- 7. DUPLICATE_CONFLICTS TABLE
-- ============================================================
-- Separate attempts preserve idempotency for duplicates and invalid uploads,
-- which cannot be inserted into invoices because of the canonical business key.
CREATE TABLE invoice_requests (
    request_id UUID PRIMARY KEY CHECK (substring(request_id::text, 15, 1) = '4'),
    file_hash TEXT NOT NULL CHECK (file_hash ~ '^[0-9a-f]{64}$'),
    invoice_id UUID REFERENCES invoices(id),
    status VARCHAR(30) NOT NULL DEFAULT 'PROCESSING'
        CHECK (status IN ('PROCESSING','COMPLETED','REJECTED_DUPLICATE','FAILED')),
    response_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_requests_invoice ON invoice_requests(invoice_id);

CREATE TABLE duplicate_conflicts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID NOT NULL REFERENCES invoice_requests(request_id),
    invoice_id UUID REFERENCES invoices(id) ON DELETE RESTRICT,
    existing_invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    conflict_type VARCHAR(30) NOT NULL CHECK (conflict_type IN ('EXACT_FILE','AMOUNT_MISMATCH','DATE_MISMATCH','FILE_CONTENT_DIFFERS')),                 -- EXACT_FILE, AMOUNT_MISMATCH, DATE_MISMATCH, FILE_CONTENT_DIFFERS
    conflict_detail JSONB,                              -- Details of the conflict
    resolved BOOLEAN NOT NULL DEFAULT FALSE,
    resolved_by VARCHAR(100),
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_not_self CHECK (invoice_id != existing_invoice_id)
);

-- Indexes for duplicate_conflicts
CREATE INDEX idx_duplicate_conflicts_request ON duplicate_conflicts(request_id);
CREATE INDEX idx_duplicate_conflicts_invoice ON duplicate_conflicts(invoice_id);
CREATE INDEX idx_duplicate_conflicts_existing ON duplicate_conflicts(existing_invoice_id);
CREATE INDEX idx_duplicate_conflicts_resolved ON duplicate_conflicts(resolved);

-- ============================================================
-- 8. EXTRACTION_RESULTS TABLE
-- ============================================================
CREATE TABLE extraction_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    method VARCHAR(40) NOT NULL CHECK (method IN ('pdfplumber','pdfplumber+tesseract','pdfplumber+tesseract+llm','llm_fallback_timeout')),                        -- pdfplumber, pdfplumber+tesseract, pdfplumber+tesseract+llm
    raw_text TEXT,                                      -- Full extracted text
    structured_json JSONB,                              -- Structured extraction result
    confidence_signals JSONB,                           -- {extraction_completeness, arithmetic_consistency, vendor_similarity, ocr_mean_confidence, po_match_quality}
    processing_time_ms INTEGER NOT NULL CHECK (processing_time_ms >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for extraction_results
CREATE INDEX idx_extraction_results_invoice ON extraction_results(invoice_id);
CREATE INDEX idx_extraction_results_method ON extraction_results(method);

-- ============================================================
-- 9. REVIEW_ACTIONS TABLE
-- ============================================================
CREATE TABLE review_actions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    reviewer_id VARCHAR(100) NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    field_changed VARCHAR(100) NOT NULL,                -- e.g., total, vendor_id, invoice_number, line_items
    old_value JSONB,
    new_value JSONB,
    comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for review_actions
CREATE INDEX idx_review_actions_invoice ON review_actions(invoice_id);
CREATE INDEX idx_review_actions_reviewer ON review_actions(reviewer_id);

-- ============================================================
-- TRIGGER FUNCTION: updated_at
-- ============================================================
-- Current approved contributions, replaced rather than added again on review.
CREATE TABLE invoice_po_allocations (
    invoice_id UUID NOT NULL REFERENCES invoices(id),
    po_id UUID NOT NULL REFERENCES purchase_orders(id),
    amount NUMERIC(19,4) NOT NULL CHECK (amount >= 0),
    line_quantities JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(line_quantities) = 'array'),
    PRIMARY KEY (invoice_id, po_id)
);
CREATE INDEX idx_allocations_po ON invoice_po_allocations(po_id);
CREATE INDEX idx_invoices_status_created ON invoices(status, created_at);
CREATE INDEX idx_po_created ON purchase_orders(created_at);

CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = clock_timestamp();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Apply updated_at trigger to tables with updated_at column
CREATE TRIGGER update_invoices_updated_at
    BEFORE UPDATE ON invoices
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_purchase_orders_updated_at
    BEFORE UPDATE ON purchase_orders
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_requests_updated_at
    BEFORE UPDATE ON invoice_requests
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- ============================================================
-- HELPER FUNCTIONS
-- ============================================================

-- Function to calculate deviation percentage
-- deviation = (invoice_total - po_remaining_balance) / po_authorized_amount * 100
CREATE OR REPLACE FUNCTION calculate_deviation_pct(
    p_invoice_total NUMERIC,
    p_po_authorized NUMERIC,
    p_po_invoiced_to_date NUMERIC
)
RETURNS NUMERIC AS $$
DECLARE
    v_remaining NUMERIC;
    v_deviation NUMERIC;
BEGIN
    IF p_po_authorized <= 0 OR p_invoice_total < 0 OR p_po_invoiced_to_date < 0 THEN
        RAISE EXCEPTION 'Invalid deviation inputs' USING ERRCODE = '22023';
    END IF;
    v_remaining := p_po_authorized - p_po_invoiced_to_date;
    v_deviation := ((p_invoice_total - v_remaining) / p_po_authorized) * 100;
    RETURN v_deviation; -- never round before policy lookup
END;
$$ LANGUAGE plpgsql IMMUTABLE STRICT;

-- Function to get tolerance decision based on deviation
CREATE OR REPLACE FUNCTION get_tolerance_decision(p_deviation_pct NUMERIC)
RETURNS TABLE (
    tier VARCHAR(30),
    decision VARCHAR(30),
    requires_review BOOLEAN
) AS $$
BEGIN
    RETURN QUERY
    SELECT tp.tier, tp.decision, tp.requires_review
    FROM tolerance_policies tp
    WHERE tp.is_active = TRUE
      AND ((tp.tier = 'EXACT' AND GREATEST(p_deviation_pct, 0) = 0)
        OR (tp.tier <> 'EXACT' AND p_deviation_pct > tp.min_deviation_pct
          AND (tp.max_deviation_pct IS NULL OR p_deviation_pct <= tp.max_deviation_pct)))
    ORDER BY tp.min_deviation_pct DESC
    LIMIT 1;
END;
$$ LANGUAGE plpgsql STABLE STRICT;

-- Posting must update allocations, all POs, quantities, audit, and request response
-- in one transaction. See ARCHITECTURE.md; no independently incrementing helper.
CREATE TABLE workflow_notifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id UUID NOT NULL REFERENCES invoice_requests(request_id),
    revision INTEGER NOT NULL CHECK (revision > 0),
    status VARCHAR(30) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_workflow_notification UNIQUE (request_id, revision, status)
);
CREATE TABLE IF NOT EXISTS approved_vendor_overrides (
    vendor_id UUID PRIMARY KEY,
    name_key TEXT NOT NULL UNIQUE,
    policy JSONB NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_requests_completed_hash ON invoice_requests(file_hash)
    WHERE status = 'COMPLETED';

COMMIT;
