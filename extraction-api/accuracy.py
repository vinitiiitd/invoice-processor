"""Reproducible field accuracy, wall latency, and observed provider-call telemetry."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import time
from uuid import uuid4

from extract_pdf import extract_pdf

ROOT=Path(__file__).resolve().parent
PIPELINES=('pdfplumber_only','pdfplumber_tesseract','pdfplumber_tesseract_llm')
MONEY={'subtotal','tax','total','quantity','unit_price','line_total'}


def normalize(value,key=''):
    if value is None: return None
    if key in MONEY:
        return str(Decimal(str(value)).normalize())
    if isinstance(value,dict):
        return tuple(sorted((k,normalize(v,k)) for k,v in value.items() if v is not None))
    if isinstance(value,list): return tuple(normalize(v,key) for v in value)
    return str(value).strip() if isinstance(value,str) else value


def atoms(value,field):
    if value is None or value==[] or value=='': return Counter()
    if isinstance(value,list): return Counter(normalize(item,field) for item in value)
    return Counter([normalize(value,field)])


def score_field(extracted,truth,field):
    actual,expected=atoms(extracted.get(field),field),atoms(truth.get(field),field)
    tp=sum((actual & expected).values())
    return {'tp':tp,'fp':sum(actual.values())-tp,'fn':sum(expected.values())-tp}


def summarize(counts):
    tp,fp,fn=(counts[k] for k in ('tp','fp','fn'))
    precision=tp/(tp+fp) if tp+fp else 0.0
    recall=tp/(tp+fn) if tp+fn else 0.0
    return {**counts,'precision':precision,'recall':recall,
            'f1':2*precision*recall/(precision+recall) if precision+recall else 0.0}


def actual_cost(calls):
    if not calls: return Decimal(0)
    if any(c.get('billed_cost_usd') is None or c.get('cost_source')!='provider_billing' for c in calls):
        return None
    return sum((Decimal(c['billed_cost_usd']) for c in calls),Decimal(0))


async def evaluate(fixtures=None):
    folder=Path(fixtures or ROOT/'test_fixtures')
    truth=json.loads((folder/'ground_truth.json').read_text())
    manifest=json.loads((folder/'manifest.json').read_text())
    names=[row['filename'] for row in sorted(manifest,key=lambda r:r['processing_order'])]
    report={'generated_at':datetime.now(timezone.utc).isoformat(),'fixture_count':len(names),
        'pipelines':{},'runs':[],
        'notes':{'scoring':'Micro counts: wrong nonempty scalar = FP + FN; missing = FN. Arrays are multisets; each complete line item is one unit. Decimal values compare numerically.',
                 'latency':'Measured wall time around each full extraction; no cache, no network retries.',
                 'cost':'Zero only when no provider request was attempted. Attempted calls without provider billing amounts have null cost. Token counts are measured separately; list-price estimates are not billed costs.',
                 'fallback':'Conditional on extraction confidence below Settings.ocr_threshold; inspect provider, fallback_status and call telemetry per run.'}}
    for pipeline in PIPELINES:
        counts={field:{'tp':0,'fp':0,'fn':0} for field in next(iter(truth.values()))}
        runs=[]
        for name in names:
            start=time.perf_counter()
            result=await extract_pdf((folder/'invoices'/name).read_bytes(),uuid4(),pipeline)
            elapsed=(time.perf_counter()-start)*1000
            fields=result.fields.model_dump(mode='json')
            for field in counts:
                scores=score_field(fields,truth[name],field)
                for key in scores: counts[field][key]+=scores[key]
            calls=[c.model_dump(mode='json') for c in result.llm_calls]
            cost=actual_cost(calls)
            run={'filename':name,'pipeline':pipeline,'latency_ms':round(elapsed,3),
                 'extraction_latency_ms':result.processing_time_ms,'fallback_status':result.fallback_status,
                 'method':result.extraction_method,'confidence':result.extraction_confidence,
                 'actual_cost_usd':str(cost) if cost is not None else None,'llm_calls':calls}
            report['runs'].append(run);runs.append(run)
        known=all(r['actual_cost_usd'] is not None for r in runs)
        costs=[Decimal(r['actual_cost_usd']) for r in runs if r['actual_cost_usd'] is not None]
        report['pipelines'][pipeline]={**{f:summarize(c) for f,c in counts.items()},
            'avg_latency_ms':sum(r['latency_ms'] for r in runs)/len(runs),
            'avg_cost_usd':str(sum(costs)/len(runs)) if known else None,
            'cost_coverage':sum(r['actual_cost_usd'] is not None for r in runs)/len(runs),
            'llm_calls':sum(len(r['llm_calls']) for r in runs),
            'fallback_status_counts':dict(Counter(r['fallback_status'] for r in runs))}
    return report


def print_report(report):
    for pipeline,metrics in report['pipelines'].items():
        print('\n'+pipeline+'\n  Field                 Precision   Recall       F1')
        for name,values in metrics.items():
            if isinstance(values,dict) and 'f1' in values:
                print(f"  {name:21} {values['precision']:9.3f} {values['recall']:8.3f} {values['f1']:8.3f}")
        print(f"  Wall latency: {metrics['avg_latency_ms']:.2f} ms/invoice; actual cost: {metrics['avg_cost_usd']} USD/invoice; provider calls: {metrics['llm_calls']}")
        print('  Fallback states:',metrics['fallback_status_counts'])


def write_report(report,destination):
    destination=Path(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix('.tmp')
    temp.write_text(json.dumps(report,indent=2)+'\n');temp.replace(destination)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=ROOT/'extraction_metrics.json')
    parser.add_argument('--fixtures',type=Path)
    parser.add_argument('--run-llm',action='store_true')
    args=parser.parse_args()
    if not args.run_llm:
        import os
        os.environ.pop('ANTHROPIC_API_KEY',None)
        os.environ.pop('ANTHROPIC_MODEL',None)
        os.environ.pop('NVIDIA_API_KEY',None)
    result=asyncio.run(evaluate(args.fixtures));print_report(result);write_report(result,args.output)
