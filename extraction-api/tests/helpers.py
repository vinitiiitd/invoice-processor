import asyncio
import json
from pathlib import Path
from uuid import uuid4

from decision_service import decide_request, persist_extraction
from extract_pdf import extract_pdf
from test_fixtures.generate_test_pdfs import draw_invoice

FIXTURES = Path(__file__).resolve().parents[1]/'test_fixtures'
MANIFEST = json.loads((FIXTURES/'manifest.json').read_text())


def run(coro):
    return asyncio.run(coro)


async def fixture_extraction(filename):
    return await extract_pdf((FIXTURES/'invoices'/filename).read_bytes(),uuid4(),'pdfplumber_tesseract')


async def ingest(database,extraction):
    async with database.sessions() as session:
        await persist_extraction(session,extraction)
        return await decide_request(session,extraction)


async def synthetic_extraction(number,po='PO-2026-002',quantity=1,unit_price='100.00',tax='0.00'):
    from decimal import Decimal
    subtotal = Decimal(str(quantity))*Decimal(unit_price)
    fields = {'vendor_name':'Acme Corporation','invoice_number':'INV-'+number,
        'invoice_date':'2026-01-15','currency':'USD',
        'line_items':[{'description':'Platform Support','quantity':quantity,
                       'unit_price':unit_price,'line_total':str(subtotal)}],
        'subtotal':str(subtotal),'tax':tax,'total':str(subtotal+Decimal(tax)),
        'po_references':[po] if po else []}
    return await extract_pdf(draw_invoice(fields),uuid4(),'pdfplumber_only')
