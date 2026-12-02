"""Prepare a separate, fresh Compose project for browser tests; never reset live data."""
import argparse
import json
from pathlib import Path
import subprocess

parser=argparse.ArgumentParser()
parser.add_argument('--project',default='invoice-dashboard-test')
parser.add_argument('--compose-file',default='compose.yaml')
parser.add_argument('--output',default='tmp/day5/test-compose.json')
args=parser.parse_args()
root=Path(__file__).resolve().parent.parent
result=subprocess.run(['sh',str(root/'deployment/colima-compose.sh'),'-f',str(root/args.compose_file),'config','--no-interpolate','--format','json'],check=True,capture_output=True,text=True)
config=json.loads(result.stdout)
config['name']=args.project
for name,volume in config.get('volumes',{}).items():
    volume['name']=args.project+'_'+name
for name,network in config.get('networks',{}).items():
    network['name']=args.project+'_'+name
ports={'postgres':5433,'fastapi':8001,'n8n':5679,'dashboard':3001}
for name,service in config['services'].items():
    if name in {'fastapi','dashboard'}:
        service.pop('build',None)
        service['image']='invoice-processor-'+name+':latest'
    for port in service.get('ports',[]):
        port['published']=str(ports[name])
    for volume in service.get('volumes',[]):
        if volume.get('type')=='bind':
            volume['source']=str((root/volume['source']).resolve())
config['services']['fastapi']['environment'].update(PUBLIC_API_URL='http://localhost:8001',PUBLIC_REVIEW_WEBHOOK_URL='http://localhost:5679/webhook/invoice-review')
for secret in config.get('secrets',{}).values():
    if 'file' in secret: secret['file']=str((root/secret['file']).resolve())
path=root/args.output
path.parent.mkdir(parents=True,exist_ok=True)
path.write_text(json.dumps(config,indent=2)+'\n')
path.chmod(0o600)
print(f'Prepared {args.output} for {args.project} (isolated volumes; ports 3001/5679/8001/5433).')
