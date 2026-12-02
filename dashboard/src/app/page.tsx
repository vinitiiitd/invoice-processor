'use client';
import Link from 'next/link';
import {useRef, useState} from 'react';
import {useQueryClient} from '@tanstack/react-query';
import {UploadCloud, FileText, X, LockKeyhole, Workflow, ShieldCheck} from 'lucide-react';
import AnalyticsCards from '@/components/AnalyticsCards';
import LiveRunView from '@/components/LiveRunView';
import DecisionSummary from '@/components/DecisionSummary';
import {Badge, ErrorBox} from '@/components/Shared';
import {uploadInvoice, ApiError} from '@/lib/api';
import type {Decision} from '@/lib/types';

interface BatchItem {
  key: string;
  file: File;
  requestId: string;
  status: 'queued' | 'processing' | 'done' | 'error';
  decision?: Decision;
  error?: string;
}

async function readBase64(file: File): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

export default function UploadPage() {
  const input = useRef<HTMLInputElement>(null);
  const client = useQueryClient();
  const [files, setFiles] = useState<File[]>([]);
  const [batch, setBatch] = useState<BatchItem[]>([]);
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [requestId, setRequestId] = useState('');
  const [result, setResult] = useState<Decision | null>(null);
  const [error, setError] = useState<unknown>(null);

  function chooseList(list: FileList | null) {
    if (!list || list.length === 0) return;
    const selected = Array.from(list);
    const invalid = selected.find(f => !f.name.toLowerCase().endsWith('.pdf') || f.size > 20 * 1024 * 1024);
    if (invalid) {
      setError(new Error(`Choose PDF files up to 20 MB each (${invalid.name} is invalid).`));
      return;
    }
    setFiles(selected);
    setBatch([]);
    setRequestId('');
    setResult(null);
    setError(null);
  }

  async function process() {
    if (files.length === 0) return;
    if (files.length === 1) {
      const file = files[0];
      const id = requestId || crypto.randomUUID();
      setRequestId(id);
      setBusy(true);
      setError(null);
      try {
        const base64 = await readBase64(file);
        const decision = await uploadInvoice({request_id: id, file_base64: base64, filename: file.name});
        setResult(decision);
        client.invalidateQueries({queryKey: ['stats']});
        client.invalidateQueries({queryKey: ['history']});
        client.invalidateQueries({queryKey: ['purchase-orders']});
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setError(new Error('This request ID belongs to a different document. Choose the file again to start a new request.'));
        } else {
          setError(e);
        }
      } finally {
        setBusy(false);
      }
      return;
    }

    const items: BatchItem[] = files.map((file, idx) => ({
      key: `${file.name}-${idx}`,
      file,
      requestId: crypto.randomUUID(),
      status: 'processing',
    }));
    setBatch(items);
    setRequestId(items[0].requestId);
    setResult(null);
    setError(null);
    setBusy(true);
    try {
      await Promise.all(
        items.map(async (item, idx) => {
          try {
            const base64 = await readBase64(item.file);
            const decision = await uploadInvoice({
              request_id: item.requestId,
              file_base64: base64,
              filename: item.file.name,
            });
            setBatch(prev => prev.map((row, i) => (i === idx ? {...row, status: 'done', decision} : row)));
          } catch (err) {
            const message = err instanceof Error ? err.message : 'Upload failed';
            setBatch(prev => prev.map((row, i) => (i === idx ? {...row, status: 'error', error: message} : row)));
          }
        }),
      );
      client.invalidateQueries({queryKey: ['stats']});
      client.invalidateQueries({queryKey: ['history']});
      client.invalidateQueries({queryKey: ['purchase-orders']});
    } finally {
      setBusy(false);
    }
  }

  const singleFile = files.length === 1 ? files[0] : null;
  const batchComplete = batch.length > 0 && batch.every(item => item.status === 'done' || item.status === 'error');

  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">DOCUMENT INTAKE</span>
          <h1>Less paperwork.<br className="mobile-break"/> More certainty.</h1>
          <p>Upload an invoice. Follow every check. Know why it was decided.</p>
        </div>
        <span className="tag"><ShieldCheck size={15}/> Policy-driven processing</span>
      </div>
      <AnalyticsCards/>
      <div className="intake-grid">
        <section className="panel upload-panel">
          <div className="panel-heading">
            <div>
              <h2>Upload an invoice</h2>
              <p>Start with one or more original PDF documents.</p>
            </div>
            <span className="step-pill">PDF</span>
          </div>
          <button
            type="button"
            disabled={busy}
            className={'dropzone ' + (drag ? 'dragging' : '')}
            onClick={() => input.current?.click()}
            onDragOver={e => {e.preventDefault(); setDrag(true);}}
            onDragLeave={() => setDrag(false)}
            onDrop={e => {e.preventDefault(); setDrag(false); if (!busy) chooseList(e.dataTransfer.files);}}
            aria-label="Choose or drop PDF invoice"
          >
            <span className="upload-icon"><UploadCloud size={30}/></span>
            <strong>Drop your invoice here</strong>
            <span>or <em>browse files</em> to upload</span>
            <small>PDF documents · single or batch · up to 20 MB each</small>
          </button>
          <input
            ref={input}
            type="file"
            multiple
            accept="application/pdf,.pdf"
            className="sr-only"
            aria-label="Invoice PDF"
            onChange={e => chooseList(e.target.files)}
          />
          {singleFile && (
            <div className="selected-file">
              <FileText size={22}/>
              <div>
                <strong>{singleFile.name}</strong>
                <small>{(singleFile.size / 1024).toFixed(0)} KB · Ready to process</small>
              </div>
              <button
                className="icon-button"
                aria-label="Remove file"
                disabled={busy}
                onClick={() => {setFiles([]); setResult(null); setRequestId('');}}
              >
                <X size={17}/>
              </button>
            </div>
          )}
          {files.length > 1 && (
            <div className="batch-list">
              {files.map((file, idx) => {
                const state = batch[idx];
                return (
                  <div className="batch-item" key={`${file.name}-${idx}`}>
                    <div className="batch-item-info">
                      <strong>{file.name}</strong>
                      <small>
                        {(file.size / 1024).toFixed(0)} KB
                        {state?.requestId ? ` · ${state.requestId}` : ''}
                        {state?.error ? ` · ${state.error}` : ''}
                      </small>
                    </div>
                    <div className="batch-item-actions">
                      {state?.decision && (
                        <>
                          <Badge status={state.decision.status}/>
                          <Link className="text-button" href={'/invoice/' + state.requestId}>View detail</Link>
                        </>
                      )}
                      {state?.status === 'processing' && <span className="spinner"/>}
                      {!state && !busy && (
                        <button
                          type="button"
                          className="icon-button"
                          aria-label={`Remove ${file.name}`}
                          onClick={() => setFiles(prev => prev.filter((_, i) => i !== idx))}
                        >
                          <X size={15}/>
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {!!error && <ErrorBox error={error}/>}
          <div className="upload-footer">
            <span><LockKeyhole size={15}/> Credentials stay on the server</span>
            <button
              className="button"
              disabled={files.length === 0 || busy || !!result || batchComplete}
              onClick={process}
            >
              {busy ? (
                <><span className="spinner"/> Processing {files.length > 1 ? `${files.length} invoices` : 'invoice'}</>
              ) : result || batchComplete ? (
                'Decision received'
              ) : error && requestId ? (
                'Retry same request'
              ) : files.length > 1 ? (
                `Process ${files.length} invoices`
              ) : (
                'Process invoice'
              )}
            </button>
          </div>
        </section>
        <aside className="intake-note">
          <span className="note-icon"><Workflow size={25}/></span>
          <span className="eyebrow">A CLEAR PATH FOR EVERY INVOICE</span>
          <h2>Checks you can<br/>actually follow.</h2>
          <p>Extraction, duplicate detection, and purchase order matching in one traceable run.</p>
          <ul>
            <li><span>01</span><div><strong>Read the source</strong><p>Extracted fields link back to the PDF.</p></div></li>
            <li><span>02</span><div><strong>Apply your policies</strong><p>Check totals, tolerances, and receipts.</p></div></li>
            <li><span>03</span><div><strong>Keep people in control</strong><p>Exceptions arrive in the review queue.</p></div></li>
          </ul>
        </aside>
      </div>
      {files.length <= 1 && requestId && (
        <>
          <div className="run-reference">Request <code>{requestId}</code></div>
          <LiveRunView requestId={requestId}/>
        </>
      )}
      {result && <DecisionSummary decision={result}/>}
      <div className="page-note">
        <ShieldCheck size={15}/> Decisions and reviewer corrections are recorded in the audit trail.
      </div>
    </>
  );
}
