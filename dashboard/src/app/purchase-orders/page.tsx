'use client';

import Link from 'next/link';
import {Fragment, useState, type FormEvent} from 'react';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {ClipboardList, ChevronDown, ChevronRight, ShieldCheck, Upload} from 'lucide-react';
import {getPurchaseOrders, getVendors, importPurchaseOrders, label, money} from '@/lib/api';
import type {POImportResult} from '@/lib/types';
import {Empty, ErrorBox, Loading} from '@/components/Shared';

const SAMPLE_CSV = `po_number,vendor_name,currency,amount_authorized,line_num,description,qty_ordered,unit_price
PO-2026-101,Acme Corporation,USD,2500.00,1,Cloud Compute Cluster,10,250.00`;

export default function PurchaseOrdersPage() {
  const queryClient = useQueryClient();
  const posQuery = useQuery({queryKey: ['purchase-orders'], queryFn: getPurchaseOrders});
  const vendorsQuery = useQuery({queryKey: ['vendors'], queryFn: getVendors});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [csvText, setCsvText] = useState('');
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<unknown>();
  const [importResult, setImportResult] = useState<POImportResult | null>(null);
  const items = posQuery.data?.items || [];
  const vendors = vendorsQuery.data?.items || [];
  const partialCount = items.filter(po => po.status === 'PARTIALLY_INVOICED').length;
  const fullCount = items.filter(po => po.status === 'FULLY_INVOICED').length;
  const withReceipts = items.filter(po => po.receipts.length > 0).length;

  function toggle(id: string) {
    setExpanded(prev => ({...prev, [id]: !prev[id]}));
  }

  async function submitCsv(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!csvText.trim()) return;
    setImporting(true);
    setImportError(undefined);
    try {
      const result = await importPurchaseOrders(csvText);
      setImportResult(result);
      queryClient.invalidateQueries({queryKey: ['purchase-orders']});
      queryClient.invalidateQueries({queryKey: ['review-queue']});
      queryClient.invalidateQueries({queryKey: ['history']});
      queryClient.invalidateQueries({queryKey: ['stats']});
    } catch (err) {
      setImportError(err);
    } finally {
      setImporting(false);
    }
  }

  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">PROCUREMENT LEDGER</span>
          <h1>Purchase orders &amp; vendors</h1>
          <p>Live cumulative PO balances, goods receipts, and allowlisted supplier mappings.</p>
        </div>
        <span className="tag"><ClipboardList size={15}/> {items.length} purchase orders</span>
      </div>

      <section className="metrics" aria-label="Purchase order summary">
        <div className="metric">
          <div className="metric-heading"><span>Total POs</span></div>
          <strong>{items.length}</strong>
          <small>Configured in PostgreSQL</small>
        </div>
        <div className="metric">
          <div className="metric-heading"><span>Partially invoiced</span></div>
          <strong>{partialCount}</strong>
          <small>Active split-PO balances</small>
        </div>
        <div className="metric">
          <div className="metric-heading"><span>Fully invoiced</span></div>
          <strong>{fullCount}</strong>
          <small>At or above authorized</small>
        </div>
        <div className="metric">
          <div className="metric-heading"><span>3-way POs</span></div>
          <strong>{withReceipts}</strong>
          <small>With goods receipts</small>
        </div>
        <div className="metric">
          <div className="metric-heading"><span>Approved vendors</span></div>
          <strong>{vendors.length}</strong>
          <small>Allowlisted suppliers</small>
        </div>
        <div className="metric">
          <div className="metric-heading"><span>Vendor aliases</span></div>
          <strong>{vendors.reduce((acc, v) => acc + (v.aliases?.length || 0), 0)}</strong>
          <small>Configured name mappings</small>
        </div>
      </section>

      <section className="panel" style={{marginBottom: 24}}>
        <div className="panel-heading">
          <div>
            <h2>Approved vendor allowlist</h2>
            <p>Canonical vendor IDs and recognized aliases used during validation and duplicate keying.</p>
          </div>
          <span className="tag"><ShieldCheck size={15}/> Allowlist active</span>
        </div>
        {vendorsQuery.error ? <ErrorBox error={vendorsQuery.error}/> : (
          <div className="vendor-chips">
            {vendors.map(vendor => (
              <div className="vendor-chip" key={vendor.vendor_id}>
                <strong>{vendor.vendor_name}</strong>
                <small>
                  Status: {vendor.status || 'Approved'} ·{' '}
                  {vendor.po_mandatory === false
                    ? `Non-PO allowed (${vendor.expense_category || 'Utility'} up to ${vendor.max_non_po_amount || '0'})`
                    : 'PO mandatory'}
                </small>
                <small>ID: <code>{vendor.vendor_id}</code></small>
                {vendor.aliases && vendor.aliases.length > 0 && (
                  <small>Aliases: {vendor.aliases.join(', ')}</small>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" style={{marginBottom: 24}}>
        <div className="panel-heading">
          <div>
            <h2>Import POs (CSV) &amp; auto-reprocess queue</h2>
            <p>Add new purchase orders from CSV and automatically re-evaluate waiting NEEDS_REVIEW invoices.</p>
          </div>
          <button type="button" className="button secondary" onClick={() => setCsvText(SAMPLE_CSV)}>
            Load sample CSV
          </button>
        </div>
        <form onSubmit={submitCsv} style={{padding: '0 27px 24px'}}>
          <textarea
            rows={4}
            aria-label="Purchase orders CSV"
            placeholder="po_number,vendor_name,currency,amount_authorized,line_num,description,qty_ordered,unit_price"
            value={csvText}
            onChange={e => setCsvText(e.target.value)}
            disabled={importing}
          />
          <div className="review-actions" style={{marginTop: 12}}>
            <button className="button" disabled={importing || !csvText.trim()}>
              <Upload size={15}/> {importing ? 'Importing…' : 'Import POs & Reprocess Queue'}
            </button>
          </div>
          {!!importError && <ErrorBox error={importError}/>}
          {importResult && (
            <div style={{marginTop: 12, fontSize: 13}}>
              <strong>Imported:</strong> {importResult.imported_pos.join(', ') || 'None'} ·{' '}
              <strong>Skipped existing:</strong> {importResult.skipped_pos.join(', ') || 'None'} ·{' '}
              <strong>Auto-reprocessed:</strong> {importResult.reprocessed.length}
              {importResult.reprocessed.length > 0 && (
                <ul style={{marginTop: 6}}>
                  {importResult.reprocessed.map(item => (
                    <li key={item.request_id}>
                      <Link className="table-link mono" href={`/invoice/${item.request_id}`}>{item.request_id}</Link>: {item.previous_status} → {item.new_status}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </form>
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>Purchase order balances</h2>
            <p>Only APPROVED and APPROVED_WITH_NOTES invoices consume PO capacity. Pending review items do not post.</p>
          </div>
        </div>
        {posQuery.error ? <ErrorBox error={posQuery.error}/> : posQuery.isPending ? <Loading/> : items.length === 0 ? (
          <Empty title="No purchase orders found">Seed the database to populate purchase orders and goods receipts.</Empty>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>PO number</th>
                  <th>Vendor</th>
                  <th>Status</th>
                  <th>Authorized</th>
                  <th>Invoiced</th>
                  <th>Remaining</th>
                  <th>Utilization</th>
                </tr>
              </thead>
              <tbody>
                {items.map(po => {
                  const isOpen = !!expanded[po.id];
                  const width = Math.min(100, Math.max(0, po.utilization_pct));
                  return (
                    <Fragment key={po.id}>
                      <tr>
                        <td>
                          <button type="button" className="text-button mono" onClick={() => toggle(po.id)} aria-expanded={isOpen}>
                            {isOpen ? <ChevronDown size={15}/> : <ChevronRight size={15}/>}
                            {po.po_number}
                          </button>
                        </td>
                        <td>{po.vendor_name}</td>
                        <td><span className="badge">{label(po.status)}</span></td>
                        <td className="amount">{money(po.amount_authorized, po.currency)}</td>
                        <td className="amount">{money(po.amount_invoiced_to_date, po.currency)}</td>
                        <td className="amount">{money(po.remaining_amount, po.currency)}</td>
                        <td>
                          <span className="po-bar" aria-hidden="true">
                            <span className={po.utilization_pct > 100 ? 'over' : ''} style={{width: `${width}%`}}/>
                          </span>
                          <span className="mono">{po.utilization_pct.toFixed(1)}%</span>
                        </td>
                      </tr>
                      {isOpen && (
                        <tr>
                          <td colSpan={7} style={{padding: 0}}>
                            <div className="po-detail-grid">
                              <div className="po-detail-box">
                                <h4>PO line items ({po.line_items.length})</h4>
                                <ul>
                                  {po.line_items.map(line => (
                                    <li key={line.line_num}>
                                      <strong>#{line.line_num} {line.description}</strong>
                                      <div className="subtle">
                                        Ordered: {line.qty_ordered} · Received: {line.qty_received} · Invoiced: {line.qty_invoiced} · Unit: {money(line.unit_price, po.currency)}
                                      </div>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                              <div className="po-detail-box">
                                <h4>Goods receipts ({po.receipts.length})</h4>
                                {po.receipts.length === 0 ? (
                                  <p className="subtle">2-way matching (no goods receipts recorded).</p>
                                ) : (
                                  <ul>
                                    {po.receipts.map(gr => (
                                      <li key={gr.gr_number}>
                                        <strong className="mono">{gr.gr_number}</strong> · {gr.received_date}
                                        <div className="subtle">
                                          {gr.line_items.map(li => `Line ${li.line_num}: qty ${li.qty_received}`).join(', ')}
                                        </div>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                              <div className="po-detail-box">
                                <h4>Posted invoice allocations ({po.allocations.length})</h4>
                                {po.allocations.length === 0 ? (
                                  <p className="subtle">No posted allocations yet.</p>
                                ) : (
                                  <ul>
                                    {po.allocations.map(alloc => (
                                      <li key={alloc.request_id}>
                                        <Link className="table-link mono" href={`/invoice/${alloc.request_id}`}>
                                          {alloc.invoice_number}
                                        </Link>{' '}
                                        — {money(alloc.amount, po.currency)} ({label(alloc.invoice_status)})
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
