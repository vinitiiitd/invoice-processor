'use client';

import Link from 'next/link';
import {useParams} from 'next/navigation';
import {useEffect, useState, type FormEvent} from 'react';
import {useQuery} from '@tanstack/react-query';
import {getInvoice, label, money, replayDecision} from '@/lib/api';
import type {Decision, Fields, Invoice, ReplayResult, ReplayScenario} from '@/lib/types';
import ReviewForm from '@/components/ReviewForm';
import {Badge, ErrorBox, Loading} from '@/components/Shared';

const fields = {
  vendor_name: 'Vendor name', invoice_number: 'Invoice number', invoice_date: 'Invoice date',
  subtotal: 'Subtotal', tax: 'Tax', discount: 'Discount', shipping: 'Shipping', total: 'Total',
} as const;

function DecisionPreview({title, decision, currency}: {title: string; decision: Decision; currency?: string}) {
  const reasons = decision.reasoning.filter(reason => reason.code === 'TOLERANCE'
    ? ['NEEDS_REVIEW','REJECTED'].includes(String(reason.decision))
    : !['PO_EXACT_MATCH', 'PO_FUZZY_MATCH', 'LINE_MATCH', 'LINE_INFERRED_PO'].includes(String(reason.code)));
  return <div className="panel replay-outcome">
    <div className="panel-heading"><h3>{title}</h3><Badge status={decision.status}/></div>
    {decision.allocations.map(allocation => {
      const calculation = decision.reasoning.find(reason => reason.code === 'TOLERANCE' && reason.po_number === allocation.po_number);
      return <div className="replay-allocation" key={allocation.po_number}>
        <strong>{allocation.po_number}</strong>
        <span>{money(calculation?.baseline_invoiced, currency)} already invoiced + {money(allocation.amount, currency)} proposed</span>
        <span>{money(calculation?.authorized, currency)} authorized · {Number(allocation.deviation_pct).toFixed(2)}% deviation</span>
        <span>{allocation.posted ? 'Posted' : 'Unposted'}</span>
      </div>;
    })}
    {reasons.length > 0 ? <ul className="replay-reasons">{reasons.map((reason, i) => <li key={i}>
      {typeof reason.field === 'string' && <strong>{label(reason.field)} · </strong>}
      {reason.code === 'TOLERANCE' ? 'Cumulative amount exceeds the approval tolerance' : String(reason.message || label(String(reason.code)))}
      {reason.code === 'QUANTITY_EXCEEDS_RECEIVED' && <span> ({String(reason.proposed_qty_invoiced)} invoiced vs {String(reason.qty_received)} received)</span>}
    </li>)}</ul> : <p className="subtle">No review blockers.</p>}
  </div>;
}

function ReplayForm({invoice, decision, onResolved}: {invoice: Invoice; decision: Decision; onResolved: () => void}) {
  const [kind, setKind] = useState(decision.allocations.length ? 'purchase-order' : 'invoice');
  const [po, setPo] = useState(decision.allocations[0]?.po_number || '');
  const [scenario, setScenario] = useState<ReplayScenario>();
  const [result, setResult] = useState<ReplayResult>();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [expired, setExpired] = useState(false);
  const [error, setError] = useState<unknown>();
  const selected = decision.allocations.find(allocation => allocation.po_number === po);
  const lines = selected?.line_quantities as {line_num: number}[] | undefined;

  useEffect(() => {
    if (!result) return;
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(result.expires_at) - Date.now()));
    return () => clearTimeout(timer);
  }, [result]);

  async function simulate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (key: string) => String(form.get(key) || '').trim();
    const payload: ReplayScenario = {request_id: invoice.request_id, expected_revision: decision.revision};
    if (kind === 'purchase-order') {
      payload.po_number = po;
      if (value('authorized')) payload.po_authorized_amount = value('authorized');
      if (value('received') || value('ordered')) {
        payload.receipt_line_num = Number(value('receipt_line'));
        if (value('received')) payload.receipt_quantity = value('received');
        if (value('ordered')) payload.ordered_quantity = value('ordered');
      }
    } else {
      const corrections: Partial<Fields> = {};
      for (const key of Object.keys(fields) as (keyof typeof fields)[]) {
        const entered = value(key);
        if (entered && entered !== invoice.fields[key]) corrections[key] = entered;
      }
      const item = value('invoice_line');
      const original = invoice.fields.line_items || [];
      const changes = {quantity: value('quantity'), unit_price: value('unit_price'), line_total: value('line_total')};
      if (item && Object.values(changes).some(Boolean)) {
        corrections.line_items = original.map((line, i) => i === Number(item) ? {
          ...line, quantity: changes.quantity || line.quantity, unit_price: changes.unit_price || line.unit_price,
          line_total: changes.line_total || line.line_total,
        } : line);
      }
      payload.corrections = corrections;
    }
    setError(undefined);
    setResult(undefined);
    setConfirm(false);
    setExpired(false);
    setBusy(true);
    try {
      setResult(await replayDecision(payload));
      setScenario(payload);
    } catch (error) {
      setError(error);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <form className="panel replay-form" onSubmit={simulate} onChange={() => {setResult(undefined); setConfirm(false)}}>
      <fieldset disabled={busy} className="form-grid">
        <label className="full">Change to simulate
          <select value={kind} onChange={e => setKind(e.target.value)}>
            <option value="invoice">Invoice correction</option>
            <option value="purchase-order" disabled={!decision.allocations.length}>PO amendment or receipt update</option>
          </select>
        </label>
        {kind === 'purchase-order' ? <>
          <label>Purchase order<select value={po} onChange={e => setPo(e.target.value)}>
            {decision.allocations.map(a => <option key={a.po_number}>{a.po_number}</option>)}
          </select></label>
          <label>Proposed authorized amount<input name="authorized" inputMode="decimal" placeholder="Keep current amount"/></label>
          <label>Receipt line<select name="receipt_line" key={po}>
            {lines?.map(line => <option key={line.line_num} value={line.line_num}>PO line {line.line_num}</option>)}
          </select></label>
          <label>Proposed ordered quantity<input name="ordered" inputMode="decimal" placeholder="Keep current order"/></label>
          <label>Proposed total received quantity<input name="received" inputMode="decimal" placeholder="Keep current receipts"/></label>
        </> : <>
          {Object.entries(fields).map(([key, name]) => <label key={key}>{name}
            <input name={key} type={key === 'invoice_date' ? 'date' : 'text'} placeholder={invoice.fields[key as keyof typeof fields] || 'Unavailable'}/>
          </label>)}
          <label className="full">Invoice line<select name="invoice_line">
            <option value="">Keep line items unchanged</option>
            {invoice.fields.line_items?.map((line, i) => <option key={i} value={i}>{i + 1}. {line.description}</option>)}
          </select></label>
          <label>Line quantity<input name="quantity" inputMode="decimal"/></label>
          <label>Unit price<input name="unit_price" inputMode="decimal"/></label>
          <label>Line total<input name="line_total" inputMode="decimal"/></label>
        </>}
      </fieldset>
      <div className="review-actions"><button className="button" disabled={busy}>{busy ? 'Checking…' : 'Preview decision'}</button></div>
      {!!error && <ErrorBox error={error}/>}
    </form>
    {result && <>
      <div className="detail-grid replay-grid">
        <DecisionPreview title="Recorded decision" decision={result.recorded} currency={invoice.fields.currency || undefined}/>
        <DecisionPreview title="Hypothetical decision" decision={result.preview} currency={invoice.fields.currency || undefined}/>
      </div>
      <p role="status" className="footnote">{expired ? 'Preview expired. Run it again to check current amounts and receipts.'
        : 'Preview is valid for 30 seconds. Approval runs current checks again.'}</p>
      {scenario?.corrections && <button className="button secondary" disabled={expired && !confirm} onClick={() => setConfirm(!confirm)}>
        {confirm ? 'Close correction form' : 'Review these corrections'}
      </button>}
      {confirm && scenario?.corrections && <ReviewForm id={invoice.request_id} onResolved={onResolved}
        draft={{revision: result.recorded.revision, corrections: scenario.corrections}}/>}
    </>}
  </>;
}

export default function ReplayPage() {
  const {id} = useParams<{id: string}>();
  const query = useQuery({queryKey: ['invoice', id], queryFn: () => getInvoice(id)});
  if (query.error) return <ErrorBox error={query.error}/>;
  if (!query.data) return <Loading/>;
  const invoice = query.data;
  if (!invoice.decision || invoice.decision.status === 'REJECTED_DUPLICATE') return <p>Open a decided, canonical invoice to replay it.</p>;
  return <>
    <Link className="back-link" href={'/invoice/' + id}>Invoice detail</Link>
    <div className="page-heading"><div><h1>Decision Replay</h1>
      <p>{invoice.fields.invoice_number || 'Invoice submission'} · Test changes without posting allocations.</p></div>
    </div>
    <ReplayForm key={invoice.decision.revision} invoice={invoice} decision={invoice.decision} onResolved={() => query.refetch()}/>
  </>;
}
