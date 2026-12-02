#!/usr/bin/env python3
"""Copy existing credentials into private Compose secret files without rotation."""
import os
from pathlib import Path
import shlex

root=Path(__file__).resolve().parent.parent
values={}
source=root/'.env'
if source.exists():
    for line in source.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'): continue
        key,value=line.split('=',1)
        parsed=shlex.split(value,comments=True)
        values[key]=parsed[0] if parsed else ''
values.update({k:v for k,v in os.environ.items() if k in {
    'POSTGRES_PASSWORD','N8N_ENCRYPTION_KEY','WORKFLOW_API_TOKEN','REVIEW_PASSWORD','ANTHROPIC_API_KEY',
    'NVIDIA_API_KEY'}})
keys={'postgres_password':'POSTGRES_PASSWORD','n8n_encryption_key':'N8N_ENCRYPTION_KEY',
      'workflow_api_token':'WORKFLOW_API_TOKEN','review_password':'REVIEW_PASSWORD',
      'anthropic_api_key':'ANTHROPIC_API_KEY','nvidia_api_key':'NVIDIA_API_KEY'}
folder=root/'.secrets'
folder.mkdir(mode=0o700,exist_ok=True);folder.chmod(0o700)
for filename,key in keys.items():
    destination=folder/filename
    value=values.get(key,'')
    if key=='NVIDIA_API_KEY' and key not in values and destination.exists():
        value=destination.read_text().rstrip('\r\n')
    if not value and key not in {'ANTHROPIC_API_KEY','NVIDIA_API_KEY'}:
        raise SystemExit(f'Missing required credential: {key}')
    if destination.exists():
        if destination.read_text().rstrip('\n')!=value:
            raise SystemExit(f'{filename} differs; rotate it deliberately with the corresponding service credentials.')
    else:
        destination.write_text(value+'\n')
    # A private host directory gates traversal; individual mounted files must be
    # readable by distinct non-root service UIDs. Compose file-bind uid/mode is ignored.
    destination.chmod(0o444)
print('Prepared mounted secret files in private .secrets; existing credentials preserved.')
