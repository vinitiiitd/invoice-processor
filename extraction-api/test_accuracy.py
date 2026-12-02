"""Day 6 measured corpus evaluation. No paid calls without --run-llm."""
import asyncio
from decimal import Decimal
import os
from pathlib import Path

import pytest

from accuracy import actual_cost, evaluate, print_report, score_field, summarize, write_report


def test_three_pipeline_accuracy(request,monkeypatch):
    if not request.config.getoption('--run-llm'):
        monkeypatch.delenv('ANTHROPIC_API_KEY',raising=False)
        monkeypatch.delenv('ANTHROPIC_MODEL',raising=False)
    report=asyncio.run(evaluate())
    print_report(report)
    destination=Path(os.getenv('EXTRACTION_METRICS_PATH',Path(__file__).parent/'extraction_metrics.json'))
    write_report(report,destination)
    assert report['fixture_count']==15 and len(report['runs'])==45
    assert len(report['pipelines'])==3
    for pipeline,fields in report['pipelines'].items():
        assert fields['avg_latency_ms']>0
        for field in ('vendor_name','invoice_number','total','line_items'):
            assert 0<=fields[field]['f1']<=1
        if pipeline!='pdfplumber_only':
            assert fields['invoice_number']['f1']==1
            assert fields['total']['f1']==1
    if not request.config.getoption('--run-llm'):
        assert all(run['llm_calls']==[] for run in report['runs'])
        assert report['pipelines']['pdfplumber_tesseract_llm']['avg_cost_usd']=='0'


def test_wrong_values_and_partial_line_items_are_not_true_positives():
    assert score_field({'total':'100.00'},{'total':'100'},'total')=={'tp':1,'fp':0,'fn':0}
    assert score_field({'total':'99'},{'total':'100'},'total')=={'tp':0,'fp':1,'fn':1}
    assert score_field({}, {'total':'100'},'total')=={'tp':0,'fp':0,'fn':1}
    rows=[{'description':'Part','quantity':'1.00','line_total':'10'}]
    assert score_field({'line_items':rows*2},{'line_items':rows},'line_items')=={'tp':1,'fp':1,'fn':0}
    wrong=[{**rows[0],'quantity':'2'}]
    assert score_field({'line_items':wrong},{'line_items':rows},'line_items')=={'tp':0,'fp':1,'fn':1}
    assert summarize({'tp':1,'fp':1,'fn':0})['precision']==0.5


def test_billed_cost_is_never_inferred_from_tokens():
    assert actual_cost([])==0
    assert actual_cost([{'input_tokens':100,'billed_cost_usd':None}]) is None
    assert actual_cost([{'billed_cost_usd':'0.001234','cost_source':'provider_billing'}])==Decimal('0.001234')
    assert actual_cost([{'billed_cost_usd':'0.01','cost_source':'estimated'}]) is None
