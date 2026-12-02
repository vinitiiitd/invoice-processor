'use client';

import {useState, type FormEvent} from 'react';
import {useQueryClient} from '@tanstack/react-query';
import {label, saveExceptionBrief} from '@/lib/api';
import type {Decision, Evidence, ExceptionBrief as Brief, Extraction} from '@/lib/types';
import {ErrorBox} from './Shared';

const owners = {AP: 'Accounts Payable', Receiving: 'Receiving', Buyer: 'Buyer'};

function suggestion(decision: Decision): Pick<Brief, 'owner' | 'next_action'> {
  const codes = new Set(decision.reasoning.map(reason => reason.code));
  if (codes.has('UNKNOWN_VENDOR') || codes.has('MISSING_FIELD')) {
    return {owner: 'AP', next_action: 'Verify supplier details and obtain the missing invoice fields.'};
  }
  if (codes.has('QUANTITY_EXCEEDS_RECEIVED')) {
    return {owner: 'Receiving', next_action: 'Reconcile the received quantity with the invoice and PO.'};
  }
  return {owner: 'Buyer', next_action: 'Review the PO match, authorization and tolerance before approval.'};
}

function evidenceText(field: string) {
  const line = /^line_items[.\[]([0-9]+)\]?\.(.*)$/.exec(field);
  return line ? `Line ${Number(line[1]) + 1} ${label(line[2])}` : label(field);
}

export default function ExceptionBrief({decision, extraction, saved, onEvidence}: {
  decision: Decision;
  extraction: Extraction;
  saved?: Brief | null;
  onEvidence: (value: Evidence[]) => void;
}) {
  const queryClient = useQueryClient();
  const initial = saved || suggestion(decision);
  const [brief, setBrief] = useState(saved);
  const [owner, setOwner] = useState(initial.owner);
  const [nextAction, setNextAction] = useState(initial.next_action);
  const [dueDate, setDueDate] = useState(saved?.due_date || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const evidence = extraction.source_evidence;
  const reasonFields = decision.reasoning.flatMap(reason => typeof reason.field === 'string' ? [reason.field] : []);
  const links = [...new Set([...reasonFields, 'invoice_number', 'vendor_name', 'total', 'line_items'])]
    .filter(field => evidence[field]?.length);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      const updated = await saveExceptionBrief(decision.request_id, {
        expected_revision: decision.revision, expected_version: brief?.version ?? 0,
        owner, next_action: nextAction.trim(), due_date: dueDate || null,
      });
      setBrief(updated);
      queryClient.invalidateQueries({queryKey: ['invoice', decision.request_id]});
      queryClient.invalidateQueries({queryKey: ['audit', decision.request_id]});
      queryClient.invalidateQueries({queryKey: ['review-queue']});
    } catch (error) {
      setError(error);
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel exception-brief" aria-labelledby="exception-brief-title">
    <div className="panel-heading"><h2 id="exception-brief-title">Exception Brief</h2>
      <span className="subtle" role="status">{brief ? `Assignment saved · Revision ${brief.revision}` : 'Suggested assignment'}</span>
    </div>
    <form onSubmit={save}>
      <fieldset className="form-grid" disabled={busy}>
        <label>Owner<select value={owner} onChange={event => setOwner(event.target.value as Brief['owner'])}>
          {Object.entries(owners).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select></label>
        <label>Due date<input type="date" value={dueDate} onChange={event => setDueDate(event.target.value)}/></label>
        <label className="full">Next action<input required maxLength={500} value={nextAction} onChange={event => setNextAction(event.target.value)}/></label>
      </fieldset>
      <div className="review-actions">
        <button className="button secondary" disabled={busy || !nextAction.trim()}>{busy ? 'Saving…' : 'Save exception brief'}</button>
        {links.map(field => <button className="text-button" type="button" key={field} onClick={() => onEvidence(evidence[field])}>
          {evidenceText(field)} on PDF
        </button>)}
      </div>
    </form>
    {!!error && <ErrorBox error={error}/>}
  </section>;
}
