"""Three actual automated browser rehearsals on isolated, retained volumes."""
import json
import os
from pathlib import Path
import subprocess

root=Path(__file__).resolve().parents[1]
report=root/'demo/rehearsal_results.json'
data=json.loads(report.read_text()) if report.exists() else {'attempts':[], 'completed_runs':[]}
for number in range(1,4):
    run=f'rehearsal{number}'
    if any(item['run']==run and item.get('passed') for item in data['completed_runs']):
        raise SystemExit(f'{run} already completed; do not silently replay into populated data')
    project='invoice-demo-'+run
    config=f'tmp/day7/{run}-compose.json'
    compose=['sh','deployment/colima-compose.sh','--env-file','.env','-f',config,'-p',project]
    subprocess.run(['python3','deployment/dashboard-test-config.py','--project',project,
        '--compose-file','docker-compose.prod.yml','--output',config],cwd=root,check=True)
    try:
        subprocess.run(compose+['up','-d','--wait'],cwd=root,check=True)
        subprocess.run(compose+['exec','-T','fastapi','python','database.py','--seed'],cwd=root,check=True)
        env=os.environ.copy();env['DEMO_RUN']=run
        args=['node','demo/record-demo.cjs']+(['--capture'] if number==3 else [])
        subprocess.run(args,cwd=root,env=env,check=True)
        result=json.loads((root/f'tmp/day7/{run}/results.json').read_text())
        data['completed_runs'].append(result)
        report.write_text(json.dumps(data,indent=2)+'\n')
        print(f'COMPLETED {run}',flush=True)
    except subprocess.CalledProcessError as error:
        data['attempts'].append({'run':run,'passed':False,'exit_code':error.returncode,
            'context':'Actual browser rehearsal failed; project volumes retained for diagnosis.'})
        report.write_text(json.dumps(data,indent=2)+'\n')
        raise
    finally:
        subprocess.run(compose+['down'],cwd=root,check=True)
