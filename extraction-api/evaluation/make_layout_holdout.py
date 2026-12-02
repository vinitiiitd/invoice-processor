"""Create three frozen synthetic invoice layouts for an evaluation outside the 15 fixtures.

Usage: python evaluation/make_layout_holdout.py /tmp/invoice-layout-holdout
Then: python accuracy.py --fixtures /tmp/invoice-layout-holdout --output /tmp/scores.json
"""
import io
import json
from pathlib import Path
import sys

import pdfplumber
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

output = Path(sys.argv[1])
invoices = output / 'invoices'
invoices.mkdir(parents=True, exist_ok=True)
truth, manifest = {}, []
cases = [
    ('field-service', 'Southbank Lift Works', 'LM-497', '2026-08-12', 'Lift inspection', 2, 85, 8),
    ('power-statement', 'Metro Power & Grid', 'MTR/8051', None, 'Metered power', 4, 95, 0),
    ('parts-scan', 'North Arc Parts', '7281904', '2026-09-02', 'Valve insert', 6, 19, 6),
]
for i, (layout, vendor, number, issued, item, qty, price, tax) in enumerate(cases):
    name = layout+'.pdf'
    source = io.BytesIO()
    page = Canvas(source,pagesize=(560,510),invariant=1)
    page.setFillColorRGB(0.12,0.23,0.29)
    page.setFont('Helvetica-Bold',19)
    page.drawString(38,465,vendor)
    page.setFont('Helvetica',11)
    headers = [
        ['FIELD SERVICE INVOICE','Invoice number: '+number,'Issue date: '+str(issued)],
        ['POWER STATEMENT','Bill reference  '+number,'Service period ended: 2026-08-31','Due date: 2026-09-30'],
        ['PARTS INVOICE','Bill No. '+number,'Invoice date: '+str(issued)],
    ][i]
    for row, label in enumerate(headers):
        page.drawString(38,426-row*20,label)
    page.drawString(38,315,'Bill to: Zamp Technologies')
    page.drawRightString(520,315,'Currency: USD')
    columns=[38,272,360,450]
    page.line(38,280,520,280)
    for x, label in zip(columns,['Description','Quantity','Unit price','Amount']):
        page.drawString(x,259,label)
    for x, value in zip(columns,[item,str(qty),f'{price:.2f}',f'{qty*price:.2f}']):
        page.drawString(x,231,value)
    page.line(38,212,520,212)
    for row, (label, value) in enumerate([('Subtotal',qty*price),('Tax',tax),('Amount due',qty*price+tax)]):
        page.drawString(340,174-row*22,label)
        page.drawRightString(519,174-row*22,f'{value:.2f}')
    page.setFont('Helvetica',8)
    page.drawString(38,36,'Synthetic invoice for layout evaluation')
    page.save()
    data = source.getvalue()
    if layout=='parts-scan':
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            raster = pdf.pages[0].to_image(resolution=145).original.convert('L')
        scanned = io.BytesIO()
        page = Canvas(scanned,pagesize=(560,510),invariant=1)
        page.drawImage(ImageReader(raster),0,0,width=560,height=510)
        page.save()
        data = scanned.getvalue()
    (invoices/name).write_bytes(data)
    truth[name] = dict(vendor_name=vendor,invoice_number=number,invoice_date=issued,total=str(qty*price+tax),
        line_items=[dict(description=item,quantity=qty,unit_price=str(price),line_total=str(qty*price))])
    manifest.append(dict(filename=name,processing_order=i+1))
for name, value in [('manifest',manifest),('ground_truth',truth)]:
    (output/(name+'.json')).write_text(json.dumps(value,indent=2)+'\n')
