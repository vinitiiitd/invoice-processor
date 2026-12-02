"""Run the nine external checks on a new local deployment from a clean export.

Reuses verified local production images; this is not a clean image rebuild or
a public-host verification. All acceptance volumes are retained after shutdown.
"""
from pathlib import Path
import os
import subprocess
from urllib.parse import quote

root=Path(__file__).resolve().parents[1]
source=root/'tmp/day7/clean-source/invoice-processor'
project='invoice-day7-acceptance'
config='tmp/day7/acceptance-compose.json'
compose=['sh','deployment/colima-compose.sh','--env-file','.env','-f',config,'-p',project]
subprocess.run(['python3','deployment/dashboard-test-config.py','--project',project,
    '--compose-file','docker-compose.prod.yml','--output',config],cwd=source,check=True)
try:
    subprocess.run(compose+['up','-d','--wait'],cwd=source,check=True)
    subprocess.run(compose+['exec','-T','fastapi','python','database.py','--seed'],cwd=source,check=True)
    env=os.environ.copy()
    env.update(dict(line.split('=',1) for line in (source/'.env').read_text().splitlines() if '=' in line))
    env.update(DASHBOARD_LIVE='1',E2E_API_URL='http://127.0.0.1:8001',
        E2E_DATABASE_URL='postgresql://invoice:'+quote(env['POSTGRES_PASSWORD'],safe='')+'@127.0.0.1:5433/invoice_processor',
        DASHBOARD_TEST_OUTPUT=str(root/'tmp/day7/e2e'),
        PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    result=subprocess.run([str(root/'extraction-api/.venv/bin/python'),'-m','pytest',
        'test_e2e.py','--url=http://127.0.0.1:3001','-xvs'],cwd=root/'extraction-api',env=env,
        capture_output=True,text=True)
    content=result.stdout+result.stderr
    # Keep private credentials out of the report even if a future exception includes one.
    for key in ['POSTGRES_PASSWORD','WORKFLOW_API_TOKEN','REVIEW_PASSWORD','N8N_ENCRYPTION_KEY']:
        content=content.replace(env[key],'[redacted]').replace(quote(env[key],safe=''),'[redacted]')
    (root/'tmp/day7/e2e-tests.txt').write_text(content)
    print(content,flush=True)
    raise SystemExit(result.returncode)
finally:
    subprocess.run(compose+['down'],cwd=source,check=True)
