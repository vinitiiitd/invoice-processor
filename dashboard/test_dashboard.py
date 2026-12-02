"""Playwright acceptance tests against a fresh isolated deployment (no resets)."""
import os
import base64
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import urllib.error

import pytest

ROOT=Path(__file__).resolve().parent
pytestmark=pytest.mark.skipif(os.getenv('DASHBOARD_LIVE')!='1',reason='Set DASHBOARD_LIVE=1 and DASHBOARD_URL for isolated live browser checks')

@pytest.fixture(scope='module')
def browser_run():
    if not shutil.which('node'): pytest.skip('Node.js is required by the Playwright browser runner')
    if not os.getenv('REVIEW_PASSWORD'): pytest.fail('Set REVIEW_PASSWORD for the dashboard test deployment')
    deadline=time.monotonic()+180
    while True:
        try:
            with urllib.request.urlopen(os.environ['DASHBOARD_URL'].rstrip('/')+'/api/health',timeout=3) as response:
                if response.status==200: break
        except (OSError,urllib.error.URLError):
            if time.monotonic()>=deadline: pytest.fail('Dashboard did not become healthy within 180 seconds')
            time.sleep(2)
    def run(mode):
        result=subprocess.run(['node',str(ROOT/'scripts/test-dashboard.cjs'),mode],cwd=ROOT,
            capture_output=True,text=True,timeout=600)
        def redact(text):
            keys=['WORKFLOW_API_TOKEN','REVIEW_PASSWORD','POSTGRES_PASSWORD','N8N_ENCRYPTION_KEY','ANTHROPIC_API_KEY']
            values=[os.getenv(key) for key in keys]
            if os.getenv('REVIEW_PASSWORD'):
                values.append(base64.b64encode(('reviewer:'+os.environ['REVIEW_PASSWORD']).encode()).decode())
            for value in values:
                if value: text=text.replace(value,'[redacted]')
            return text
        print(redact(result.stdout))
        assert result.returncode==0,redact(result.stderr)
    return run

def test_01_upload_all_15_manifest_decisions_and_live_stages(browser_run): browser_run('upload')
def test_01b_decision_replay_and_exception_brief(browser_run): browser_run('replay-and-brief')
def test_02_history_filters_and_sort(browser_run): browser_run('history')
def test_03_detail_pdf_evidence_and_audit(browser_run): browser_run('detail')
def test_04_unknown_vendor_review_resolves(browser_run): browser_run('review')
def test_05_measured_analytics_auth_and_secret_boundary(browser_run): browser_run('analytics')
def test_06_mobile_layouts(browser_run): browser_run('mobile')

def test_07_clarification_and_rejection_actions(browser_run): browser_run('review-actions')
