// npm install --prefix tests && node tests/validate_schema.mjs
// PGLITE_MODULE can point at a preinstalled module for an isolated validation run.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
const { PGlite } = await import(process.env.PGLITE_MODULE || '@electric-sql/pglite');
const root = new URL('../', import.meta.url);
const db = new PGlite();
try {
  await db.exec(await readFile(new URL('DATABASE_SCHEMA.sql', root), 'utf8'));
  await db.exec(await readFile(new URL('tests/schema_checks.sql', root), 'utf8'));
  const fixtures = new URL('extraction-api/test_fixtures/', root);
  const pos = JSON.parse(await readFile(new URL('po_dataset.json', fixtures), 'utf8'));
  const grs = JSON.parse(await readFile(new URL('gr_dataset.json', fixtures), 'utf8'));
  for (const po of pos) {
    await db.query(`INSERT INTO purchase_orders
      (id,po_number,vendor_id,vendor_name,currency,status,amount_authorized,amount_invoiced_to_date,tolerance_pct)
      VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)`, [po.id, po.po_number, po.vendor_id,
      po.vendor_name, po.currency, po.status, po.amount_authorized, po.amount_invoiced_to_date, po.tolerance_pct]);
    for (const line of po.line_items) {
      await db.query(`INSERT INTO po_line_items
        (po_id,line_num,description,qty_ordered,unit_price,qty_received,qty_invoiced)
        VALUES ($1,$2,$3,$4,$5,$6,$7)`, [po.id,line.line_num,line.description,
        line.qty_ordered,line.unit_price,line.qty_received,line.qty_invoiced]);
    }
  }
  for (const gr of grs) {
    await db.query(`INSERT INTO goods_receipts(id,gr_number,po_id,received_date,line_items)
      VALUES ($1,$2,$3,$4,$5)`, [gr.id,gr.gr_number,gr.po_id,gr.received_date,JSON.stringify(gr.line_items)]);
  }
  assert.equal((await db.query('SELECT count(*)::int AS n FROM purchase_orders')).rows[0].n, 15);
  assert.equal((await db.query('SELECT count(*)::int AS n FROM goods_receipts')).rows[0].n, 8);
  console.log('PASS: schema bootstrap, constraints, normalization, tolerance boundaries, timestamps, duplicate evidence, allocations, 15 PO imports, 8 receipt imports.');
} finally {
  await db.close();
}
