'use client';
import Link from 'next/link';import {Badge,JsonBlock} from './Shared';import {label} from '@/lib/api';import type {Decision} from '@/lib/types';
function reasonTitle(reason: Record<string, unknown>) {
  if (reason.code === 'EXTRACTION_FALLBACK_INCOMPLETE') return 'Extraction model could not complete';
  if (reason.code === 'MISSING_FIELD' && typeof reason.field === 'string') {
    const line = /^line_items\.(\d+)\.(\w+)$/.exec(reason.field);
    const field = line
      ? `line ${Number(line[1]) + 1} ${label(line[2])}`
      : label(reason.field);
    return `Missing ${field}`;
  }
  return label(String(reason.code || reason.stage || reason.type || 'Policy check'));
}

export default function DecisionSummary({decision}: {decision: Decision}) {
  const title = decision.status.startsWith('APPROVED') ? 'Ready for the next step'
    : decision.status === 'NEEDS_REVIEW' ? 'A closer look is needed' : 'Decision recorded';
  return <section className="panel decision-panel" data-testid="decision-result">
    <div className="panel-heading">
      <div><span className="eyebrow">PROCESSING RESULT</span><h2>{title}</h2></div>
      <Badge status={decision.status}/>
    </div>
    <div className="reason-list">
      {decision.reasoning.map((reason, index) => <div key={index}>
        <span className="reason-index">{index + 1}</span>
        <div>
          <strong>{reasonTitle(reason)}</strong>
          <p>{String(reason.message || reason.reason || reason.detail || 'Recorded policy check')}</p>
          {typeof reason.existing_request_id === 'string' && <Link href={'/invoice/'+reason.existing_request_id}>Open prior invoice submission</Link>}
          <details><summary>Check data</summary><JsonBlock value={reason}/></details>
        </div>
      </div>)}
    </div>
    {decision.allocations.length > 0 && <div className="allocation-list">
      <h3>PO allocations</h3>
      {decision.allocations.map((allocation, index) => <div key={index}>
        <strong>{allocation.po_number}</strong><span>{allocation.amount}</span>
        <span>{allocation.deviation_pct}% deviation</span>
        <span>{allocation.posted ? 'Posted' : 'Not posted'}</span>
      </div>)}
    </div>}
    <div className="panel-footer">
      <span className="subtle">Revision {decision.revision}</span>
      <Link className="button secondary" href={'/invoice/' + decision.request_id}>View invoice detail</Link>
      {decision.status === 'NEEDS_REVIEW' && <Link className="button" href={'/review?id=' + decision.request_id}>Open review</Link>}
    </div>
  </section>;
}
