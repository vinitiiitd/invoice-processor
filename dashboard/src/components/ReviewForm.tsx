'use client';
import {useEffect, useRef, useState} from 'react';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {Check, MessageSquare, X, Plus, Trash2, ShieldCheck} from 'lucide-react';
import {approveVendor, getReview, submitReview, ApiError} from '@/lib/api';
import type {Fields, Evidence, Decision, ReviewSubmission} from '@/lib/types';
import Link from 'next/link';
import ExceptionBrief from './ExceptionBrief';
import PdfViewer from './PdfViewer';
import DecisionSummary from './DecisionSummary';
import {Badge, ErrorBox, Loading} from './Shared';

const REQUIRED_SCALARS = new Set<keyof Fields>([
  'vendor_name', 'invoice_number', 'invoice_date', 'currency', 'subtotal', 'tax', 'total',
]);

export default function ReviewForm({id, onResolved, draft}: {
  id: string;
  onResolved: () => void;
  draft?: {revision: number; corrections: Partial<Fields>};
}) {
  const q = useQuery({queryKey: ['review', id], queryFn: () => getReview(id)});
  const client = useQueryClient();
  const [fields, setFields] = useState<Fields | null>(null);
  const [comment, setComment] = useState('');
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [busy, setBusy] = useState(false);
  const [approvingVendor, setApprovingVendor] = useState(false);
  const [allowNonPo, setAllowNonPo] = useState(false);
  const [category, setCategory] = useState('');
  const [vendorMsg, setVendorMsg] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<Decision | null>(null);
  const receipt = useRef<{fingerprint: string; id: string} | null>(null);

  useEffect(() => {
    if (q.data) {
      const changes = draft?.revision === q.data.decision.revision ? draft.corrections : {};
      setFields(structuredClone({...q.data.extraction.fields, ...changes}));
      setResult(null);
      setComment('');
      setError(null);
      setVendorMsg(null);
    }
  }, [q.data, draft]);

  if (q.error) return <ErrorBox error={q.error}/>;
  if (!q.data || !fields) return <Loading/>;
  const d = q.data;
  if (draft && draft.revision !== d.decision.revision) {
    return <ErrorBox error={new Error('Invoice revision changed. Open the latest invoice and run another preview.')}/>;
  }

  function highlight(key: string) {
    const source = d.extraction.source_evidence;
    setEvidence(source[key] || Object.entries(source).filter(([k]) => k.startsWith(key + '.')).flatMap(([, v]) => v));
  }

  function set(key: keyof Fields, value: unknown) {
    setFields(p => p ? {...p, [key]: value} : p);
  }

  // Build map of field -> error message from both extraction validation and decision reasoning.
  const fieldErrors: Record<string, string> = {};
  for (const issue of d.extraction.validation.issues) {
    if (issue.field && !fieldErrors[issue.field]) fieldErrors[issue.field] = issue.message;
  }
  for (const reason of d.decision.reasoning) {
    if (typeof reason.field === 'string' && !fieldErrors[reason.field]) {
      fieldErrors[reason.field] = String(reason.message || reason.code || 'Requires attention.');
    }
  }
  // Live check: if a previously-missing required scalar is now filled in the form, clear its missing-field error;
  // conversely, if a required scalar is currently empty, show a red missing-field hint immediately.
  for (const req of REQUIRED_SCALARS) {
    if (fields.tax_mode === 'embedded' && fields.total != null && (req === 'tax' || req === 'subtotal')) continue;
    const val = fields[req];
    const empty = val === null || val === undefined || (typeof val === 'string' && !val.trim());
    if (empty) {
      fieldErrors[req] = fieldErrors[req] || 'Required field is missing.';
    } else if (fieldErrors[req] === 'Required field is missing.') {
      delete fieldErrors[req];
    }
  }
  if (vendorMsg) {
    delete fieldErrors.vendor_name;
  }
  const hasUnknownVendor = d.decision.reasoning.some(r => r.code === 'UNKNOWN_VENDOR') && !vendorMsg;

  async function handleApproveVendor() {
    if (!fields?.vendor_name?.trim()) return;
    setApprovingVendor(true);
    setError(null);
    try {
      const res = await approveVendor({
        request_id: id,
        vendor_name: fields.vendor_name.trim(),
        po_mandatory: !allowNonPo,
        expense_category: category.trim() || 'General',
        expense_terms: category.split(',').map(s => s.trim()).filter(Boolean),
        max_non_po_amount: allowNonPo ? '5000.00' : '0.00',
      });
      setVendorMsg(
        res.already_exists
          ? `${res.vendor.vendor_name} is already on the allowlist.`
          : `Added "${res.vendor.vendor_name}" to allowlist. Click "Approve after checks" to complete.`,
      );
      client.invalidateQueries({queryKey: ['vendors']});
    } catch (e) {
      setError(e);
    } finally {
      setApprovingVendor(false);
    }
  }

  async function send(action: ReviewSubmission['action']) {
    if (!fields) return;
    if (action !== 'approve' && !comment.trim()) {
      setError(new Error('Add a comment before rejecting or requesting clarification.'));
      return;
    }
    setBusy(true);
    setError(null);
    const payload = {
      request_id: id,
      invoice_id: d.decision.invoice_id,
      expected_revision: d.decision.revision,
      corrections: Object.fromEntries(Object.entries(fields).filter(([key, value]) =>
        JSON.stringify(value) !== JSON.stringify(d.extraction.fields[key as keyof Fields]))),
      comment,
      action,
      review_token: d.review_token,
    };
    const fingerprint = JSON.stringify(payload);
    if (receipt.current?.fingerprint !== fingerprint) {
      receipt.current = {fingerprint, id: crypto.randomUUID()};
    }
    try {
      const decision = await submitReview({...payload, review_id: receipt.current.id});
      setResult(decision);
      client.invalidateQueries({queryKey: ['review-queue']});
      client.invalidateQueries({queryKey: ['history']});
      client.invalidateQueries({queryKey: ['stats']});
      client.invalidateQueries({queryKey: ['invoice', id]});
      client.invalidateQueries({queryKey: ['audit', id]});
      client.invalidateQueries({queryKey: ['purchase-orders']});
      if (decision.status !== 'NEEDS_REVIEW') onResolved();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  const labels: Partial<Record<keyof Fields, string>> = {
    vendor_name: 'Vendor',
    customer_name: 'Customer',
    vendor_tax_id: 'Vendor tax ID',
    bank_account: 'Bank account as printed',
    invoice_number: 'Invoice number',
    invoice_date: 'Invoice date',
    due_date: 'Due date',
    currency: 'Currency',
    subtotal: 'Subtotal',
    tax: 'Tax',
    discount: 'Discount',
    shipping: 'Shipping / handling',
    total: 'Total',
  };

  return (
    <>
      <div className="review-title">
        <div>
          <h2>{d.extraction.fields.invoice_number || 'Invoice review'}</h2>
          <p>{d.extraction.fields.vendor_name || 'Unrecognized vendor'}</p>
        </div>
        <Badge status={result?.status || d.decision.status}/>
      </div>
      {result ? (
        <>
          <DecisionSummary decision={result}/>
          {result.status === 'NEEDS_REVIEW' && (
            <button className="button secondary" disabled={q.isFetching} onClick={() => q.refetch()}>
              Continue reviewing latest revision
            </button>
          )}
        </>
      ) : (
        <div className="detail-grid review-grid" id="review-source">
          <PdfViewer requestId={id} evidence={evidence}/>
          <section className="panel review-fields">
            <div className="panel-heading">
              <h2>{draft ? 'Confirm invoice corrections' : 'Review extracted details'}</h2>
              <span className="subtle">Revision {d.decision.revision}</span>
            </div>
            <div className="review-reasons">
              {d.decision.reasoning.map((r, i) => (
                <p key={i}>{String(r.message || r.reason || r.code || r.type || r.stage || 'Policy exception').replaceAll('_', ' ')}</p>
              ))}
            </div>
            <fieldset disabled={busy}>
              <div className="form-grid">
                <label>Tax treatment<select aria-label="Tax treatment" value={fields.tax_mode || ''}
                  onChange={event => set('tax_mode', event.target.value || null)}>
                  <option value="">Unspecified</option><option value="separated">Separate tax</option>
                  <option value="embedded">Tax included</option>
                </select></label>
                {Object.entries(labels).map(([key, text]) => {
                  const errMsg = fieldErrors[key];
                  return (
                    <label key={key} className={`${key === 'vendor_name' ? 'full' : ''} ${errMsg ? 'field-error' : ''}`}>
                      {text}
                      <input
                        aria-label={text}
                        type={['invoice_date', 'due_date'].includes(key) ? 'date' : 'text'}
                        inputMode={['subtotal', 'tax', 'discount', 'shipping', 'total'].includes(key) ? 'decimal' : undefined}
                        maxLength={key === 'currency' ? 3 : 200}
                        value={String(fields[key as keyof Fields] ?? '')}
                        onFocus={() => highlight(key)}
                        onChange={e => set(key as keyof Fields, e.target.value || null)}
                      />
                      {errMsg && <span className="field-error-text">{errMsg}</span>}
                      {key === 'vendor_name' && hasUnknownVendor && fields.vendor_name?.trim() && (
                        <div className="vendor-approve-bar">
                          <button
                            type="button"
                            className="button secondary"
                            disabled={approvingVendor || (allowNonPo && !category.trim())}
                            onClick={handleApproveVendor}
                          >
                            <ShieldCheck size={15}/> {approvingVendor ? 'Approving…' : `Approve "${fields.vendor_name.trim()}" to allowlist`}
                          </button>
                          {allowNonPo && <label>Eligible expense terms (comma separated)<input value={category} onChange={e => setCategory(e.target.value)}/></label>}
                          <label>
                            <input
                              type="checkbox"
                              checked={allowNonPo}
                              onChange={e => setAllowNonPo(e.target.checked)}
                            />
                            Allow without PO (up to $5,000)
                          </label>
                        </div>
                      )}
                      {key === 'vendor_name' && vendorMsg && (
                        <span className="success-text" style={{display: 'block', marginTop: 6}}>{vendorMsg}</span>
                      )}
                    </label>
                  );
                })}
                <label className="full">
                  PO references
                  <input
                    value={fields.po_references.join(', ')}
                    onFocus={() => highlight('po_references')}
                    onChange={e => set('po_references', e.target.value.split(',').map(v => v.trim()).filter(Boolean))}
                  />
                </label>
              </div>

              <div className="section-label">
                <h3>Line items</h3>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => set('line_items', [
                    ...fields.line_items,
                    {description: '', quantity: null, unit_price: null, line_total: null, po_number: null, po_line_num: null},
                  ])}
                >
                  <Plus size={15}/> Add line
                </button>
              </div>
              {fields.line_items.length === 0 && (
                <p className="field-error-text" style={{marginBottom: 12}}>
                  At least one line item is required. Click “+ Add line” above.
                </p>
              )}
              {fields.line_items.map((line, i) => (
                <div className="edit-line" key={i}>
                  <div className="section-label">
                    <strong>Line {i + 1}</strong>
                    <button
                      type="button"
                      className="icon-button danger-text"
                      aria-label={'Remove line ' + (i + 1)}
                      onClick={() => set('line_items', fields.line_items.filter((_, j) => j !== i))}
                    >
                      <Trash2 size={15}/>
                    </button>
                  </div>
                  <div className="form-grid">
                <label>Tax treatment<select aria-label="Tax treatment" value={fields.tax_mode || ''}
                  onChange={event => set('tax_mode', event.target.value || null)}>
                  <option value="">Unspecified</option><option value="separated">Separate tax</option>
                  <option value="embedded">Tax included</option>
                </select></label>
                    {(['description', 'quantity', 'unit_price', 'line_total', 'po_number', 'po_line_num'] as const).map(key => {
                      const linePath = `line_items.${i}.${key}`;
                      const isReqLine = key === 'description' || key === 'quantity' || key === 'unit_price' || key === 'line_total';
                      const lineEmpty = line[key] === null || line[key] === undefined || (typeof line[key] === 'string' && !line[key].trim());
                      const lineErr = fieldErrors[linePath] || (isReqLine && lineEmpty ? 'Required line value is missing.' : undefined);
                      return (
                        <label key={key} className={`${key === 'description' ? 'full' : ''} ${lineErr ? 'field-error' : ''}`}>
                          {key.replaceAll('_', ' ')}
                          <input
                            aria-label={`Line ${i + 1} ${key.replaceAll('_', ' ')}`}
                            type={key === 'po_line_num' ? 'number' : 'text'}
                            min={key === 'po_line_num' ? 1 : undefined}
                            value={line[key] ?? ''}
                            onFocus={() => highlight(linePath)}
                            onChange={e => set(
                              'line_items',
                              fields.line_items.map((l, j) => i === j ? {
                                ...l,
                                [key]: key === 'po_line_num'
                                  ? (e.target.value ? Number(e.target.value) : null)
                                  : key === 'description'
                                    ? e.target.value
                                    : e.target.value || null,
                              } : l),
                            )}
                          />
                          {lineErr && <span className="field-error-text">{lineErr}</span>}
                        </label>
                      );
                    })}
                  </div>
                </div>
              ))}

              <label className="comment-label">
                Review comment
                <textarea
                  aria-label="Review comment"
                  maxLength={2000}
                  rows={3}
                  placeholder="Explain your correction, rejection, or clarification request."
                  value={comment}
                  onChange={e => setComment(e.target.value)}
                />
              </label>
              <p className="footnote">Approval reruns validation, duplicate, PO, and receipt checks. Policy exceptions remain in review.</p>
              <div className="review-actions">
                <button className="button" onClick={() => send('approve')}>
                  <Check size={16}/> {busy ? 'Submitting…' : 'Approve after checks'}
                </button>
                <button type="button" className="button secondary" onClick={() => send('request_clarification')}>
                  <MessageSquare size={15}/> Request clarification
                </button>
                <button type="button" className="button danger" onClick={() => send('reject')}>
                  <X size={16}/> Reject
                </button>
              </div>
            </fieldset>
            {!!error && <ErrorBox error={error}/>}
            {error instanceof ApiError && error.status === 409 && (
              <button className="button secondary" onClick={() => q.refetch()}>Reload current revision</button>
            )}
          </section>
        </div>
      )}
      {!draft && !result && d.decision.status === 'NEEDS_REVIEW' && (
        <>
          <ExceptionBrief
            key={d.decision.revision}
            decision={d.decision}
            extraction={d.extraction}
            saved={d.exception_brief}
            onEvidence={value => {
              setEvidence(value);
              document.getElementById('review-source')?.scrollIntoView({block: 'nearest'});
            }}
          />
          <Link className="button secondary" href={'/invoice/' + id + '/replay'}>Decision Replay</Link>
        </>
      )}
    </>
  );
}
