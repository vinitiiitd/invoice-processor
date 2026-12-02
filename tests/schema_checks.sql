-- Run after DATABASE_SCHEMA.sql on a test database. Leaves no test rows behind.
BEGIN;
DO $$
DECLARE
    inv UUID;
    vendor UUID := gen_random_uuid();
    req UUID := gen_random_uuid();
    second_req UUID := gen_random_uuid();
    po UUID;
    stamp TIMESTAMPTZ;
    boundary NUMERIC;
    actual TEXT;
    expected TEXT;
BEGIN
    ASSERT normalize_invoice_number('inv_001/26') = 'INV00126';
    ASSERT normalize_invoice_number('---') = '';
    ASSERT calculate_deviation_pct(3700,10000,6600) = 3;
    ASSERT calculate_deviation_pct(3300,10000,0) = -67;
    BEGIN
        PERFORM calculate_deviation_pct(1,0,0);
        RAISE EXCEPTION 'Zero authorization unexpectedly accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;
    FOR boundary, expected IN SELECT * FROM (VALUES
        (-100::NUMERIC,'APPROVED'), (0,'APPROVED'),
        (0.0001,'APPROVED_WITH_NOTES'), (1.5,'APPROVED_WITH_NOTES'),
        (2,'APPROVED_WITH_NOTES'), (2.0001,'NEEDS_REVIEW'),
        (3,'NEEDS_REVIEW'), (5,'NEEDS_REVIEW'),
        (5.0001,'REJECTED'), (6,'REJECTED')) v(d,s)
    LOOP
        SELECT decision INTO actual FROM get_tolerance_decision(boundary);
        ASSERT actual = expected, format('Boundary %s: got %s', boundary, actual);
    END LOOP;
    ASSERT (SELECT count(*) FROM tolerance_policies) = 4;
    INSERT INTO invoices(request_id,file_hash,vendor_id,invoice_number,invoice_date,subtotal,tax,total)
        VALUES(req,repeat('a',64),vendor,'inv_001/26','2026-01-15',100,8,108)
        RETURNING id,updated_at INTO inv,stamp;
    ASSERT (SELECT normalized_invoice_number FROM invoices WHERE id=inv) = 'INV00126';
    BEGIN
        INSERT INTO invoices(request_id,file_hash,vendor_id,invoice_number,invoice_date,subtotal,total)
            VALUES(req,repeat('b',64),vendor,'SECOND','2026-01-15',1,1);
        RAISE EXCEPTION 'Duplicate request accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO invoices(request_id,file_hash,vendor_id,invoice_number,invoice_date,subtotal,total)
            VALUES(gen_random_uuid(),repeat('b',64),vendor,'INV-001-26','2026-01-15',1,1);
        RAISE EXCEPTION 'Duplicate normalized business key accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        UPDATE invoices SET total=-1 WHERE id=inv;
        RAISE EXCEPTION 'Negative total accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        UPDATE invoices SET invoice_number='---' WHERE id=inv;
        RAISE EXCEPTION 'Empty normalization accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        UPDATE invoices SET file_hash='not-a-hash' WHERE id=inv;
        RAISE EXCEPTION 'Invalid hash accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        UPDATE invoices SET extraction_confidence=1.1 WHERE id=inv;
        RAISE EXCEPTION 'Invalid confidence accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    UPDATE invoices SET extraction_method='pdfplumber+tesseract+llm' WHERE id=inv;
    ASSERT (SELECT updated_at > stamp FROM invoices WHERE id=inv);
    INSERT INTO purchase_orders(po_number,vendor_id,vendor_name,amount_authorized)
        VALUES('TEST-PO',vendor,'Acme',1000) RETURNING id INTO po;
    INSERT INTO po_line_items(po_id,line_num,description,qty_ordered,unit_price)
        VALUES(po,1,'Support',10,100);
    BEGIN
        INSERT INTO po_line_items(po_id,line_num,description,qty_ordered,unit_price)
            VALUES(po,1,'Duplicate line',1,1);
        RAISE EXCEPTION 'Duplicate PO line accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO audit_logs(invoice_id,stage,action)
            VALUES(gen_random_uuid(),'TEST','TEST');
        RAISE EXCEPTION 'Orphan audit accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    INSERT INTO invoice_requests(request_id,file_hash,invoice_id,status,response_json)
        VALUES(second_req,repeat('a',64),inv,'REJECTED_DUPLICATE','{"status":"REJECTED_DUPLICATE"}');
    INSERT INTO duplicate_conflicts(request_id,existing_invoice_id,conflict_type)
        VALUES(second_req,inv,'EXACT_FILE');
    ASSERT (SELECT count(*) FROM duplicate_conflicts WHERE request_id=second_req AND invoice_id IS NULL) = 1;
    INSERT INTO invoice_po_allocations(invoice_id,po_id,amount) VALUES(inv,po,108);
    BEGIN
        INSERT INTO invoice_po_allocations(invoice_id,po_id,amount) VALUES(inv,po,108);
        RAISE EXCEPTION 'Repeated allocation accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
END;
$$;
ROLLBACK;
