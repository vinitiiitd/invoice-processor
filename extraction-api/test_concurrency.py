"""Concurrent real FastAPI extraction/decision requests against isolated PostgreSQL.

Throughput covers PDF extraction + transactional decisions through ASGI, not n8n
webhooks or a network benchmark. Split-PO ordering is intentionally unspecified.
"""
import asyncio
import base64
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select

from database import InvoicePOAllocation, InvoiceRequest, POLineItem, PurchaseOrder
from main import app
from test_fixtures.generate_test_pdfs import draw_invoice
from tests.helpers import FIXTURES

pytestmark=pytest.mark.postgres


def payload(data,request_id=None):
    return {'request_id':str(request_id or uuid4()),'pdf_base64':base64.b64encode(data).decode(),
            'pipeline':'pdfplumber_only'}


async def upload(client,body):
    for _ in range(20):
        response=await client.post('/extract',json=body)
        if response.status_code!=202: break
        await asyncio.sleep(float(response.headers.get('Retry-After',2)))
    assert response.status_code==200,response.text
    decision=await client.post('/match-decide',json={'extraction':response.json()})
    assert decision.status_code==200,decision.text
    return decision.json()


def record(name,count,elapsed,results):
    path=Path(os.getenv('CONCURRENCY_METRICS_PATH',Path(__file__).parent/'concurrency_metrics.json'))
    data=json.loads(path.read_text()) if path.exists() else {}
    metric={'completed_uploads':count,'wall_seconds':elapsed,'throughput_rps':count/elapsed,
        'decisions':[r['status'] for r in results],
        'measured_at':datetime.now(timezone.utc).isoformat(),'context':os.getenv('LOAD_CONTEXT','serial test run'),
        'transport':'FastAPI ASGI + real PostgreSQL; extraction and decision included; no n8n/network transport'}
    if '_history' not in data:
        data['_history']=[{'scenario':k,**v} for k,v in data.items() if isinstance(v,dict)]
    data['_history'].append({'scenario':name,**metric})
    data[name]=metric;path.write_text(json.dumps(data,indent=2)+'\n')
    print(f'{name}: {count/elapsed:.2f} uploads/s ({elapsed:.3f}s); 0 double allocations')
    target=float(os.getenv('LOAD_MIN_RPS','5'))
    if name!='split_po_retries':
        assert metric['throughput_rps']>target,f'Measured {count/elapsed:.2f} uploads/s, target > {target}; see concurrency_metrics.json'


async def invariants(database):
    async with database.sessions() as db:
        for po in (await db.scalars(select(PurchaseOrder))).all():
            posted=await db.scalar(select(func.coalesce(func.sum(InvoicePOAllocation.amount),0)).where(InvoicePOAllocation.po_id==po.id))
            assert po.amount_invoiced_to_date==posted
        assert await db.scalar(select(func.count()).select_from(InvoicePOAllocation))==await db.scalar(
            select(func.count(func.distinct(InvoicePOAllocation.invoice_id))))


def test_ten_concurrent_uploads_same_po(decision_db,monkeypatch):
    monkeypatch.delenv('UPLOAD_DIR',raising=False)
    base=json.loads((FIXTURES/'ground_truth.json').read_text())['inv_slight_diff_02.pdf']
    bodies=[]
    for i in range(10):
        fields={**base,'invoice_number':f'INV-LOAD-SAME-{i}','subtotal':'100','tax':'0','total':'100',
            'line_items':[{'description':'Platform Support','quantity':'1','unit_price':'100','line_total':'100'}]}
        bodies.append(payload(draw_invoice(fields)))
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url='http://load') as client:
            started=time.perf_counter();results=await asyncio.gather(*(upload(client,b) for b in bodies));elapsed=time.perf_counter()-started
        assert all(r['status']=='APPROVED' for r in results)
        await invariants(decision_db)
        async with decision_db.sessions() as db:
            po=await db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_invoiced_to_date==Decimal('1000')
            line=await db.scalar(select(POLineItem).where(POLineItem.po_id==po.id));assert line.qty_invoiced==10
        record('same_po',10,elapsed,results)
    asyncio.run(exercise())


def test_ten_concurrent_uploads_different_pos(decision_db,monkeypatch):
    monkeypatch.delenv('UPLOAD_DIR',raising=False)
    orders=json.loads((FIXTURES/'po_dataset.json').read_text())[:10]
    bodies=[]
    for i,po in enumerate(orders):
        line=po['line_items'][0];subtotal=Decimal(line['qty_ordered'])*Decimal(line['unit_price'])
        fields={'vendor_name':po['vendor_name'],'invoice_number':f'INV-LOAD-DIFF-{i}',
            'invoice_date':'2026-01-15','currency':po['currency'],'subtotal':str(subtotal),
            'tax':str(Decimal(po['amount_authorized'])-subtotal),'total':po['amount_authorized'],
            'po_references':[po['po_number']],'line_items':[{'description':line['description'],
                'quantity':line['qty_ordered'],'unit_price':line['unit_price'],'line_total':str(subtotal)}]}
        bodies.append(payload(draw_invoice(fields)))
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url='http://load') as client:
            started=time.perf_counter();results=await asyncio.gather(*(upload(client,b) for b in bodies));elapsed=time.perf_counter()-started
        assert all(r['status']=='APPROVED' for r in results),results
        await invariants(decision_db)
        record('different_pos',10,elapsed,results)
    asyncio.run(exercise())


def test_split_po_ten_parallel_retries(decision_db,monkeypatch):
    monkeypatch.delenv('UPLOAD_DIR',raising=False)
    bodies=[payload((FIXTURES/f'invoices/inv_split_po_11{s}.pdf').read_bytes()) for s in 'abc']
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url='http://load') as client:
            start=time.perf_counter();results=await asyncio.gather(*(upload(client,bodies[i%3]) for i in range(10)));elapsed=time.perf_counter()-start
        unique={r['request_id']:r for r in results}
        assert len(unique)==3
        assert sum(r['status']=='APPROVED' for r in unique.values())==2
        assert sum(r['status']=='NEEDS_REVIEW' for r in unique.values())==1
        assert all(r==unique[r['request_id']] for r in results)
        await invariants(decision_db)
        async with decision_db.sessions() as db:
            assert await db.scalar(select(func.count()).select_from(InvoiceRequest))==3
            po=await db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-008'))
            assert po.amount_invoiced_to_date in {Decimal('6600'),Decimal('7000')}
            assert await db.scalar(select(func.count()).select_from(InvoicePOAllocation))==2
        record('split_po_retries',10,elapsed,results)
    asyncio.run(exercise())
