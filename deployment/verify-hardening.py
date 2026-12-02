#!/usr/bin/env python3
"""Inspect the running deployment without printing credentials or container env."""
import json
import os
from pathlib import Path
import subprocess

root=Path(__file__).resolve().parent.parent
env=dict(os.environ)
socket=Path.home()/'.colima/invoice/docker.sock'
if socket.is_socket():
    env.update(DOCKER_HOST='unix://'+str(socket),DOCKER_CONFIG=str(root/'tmp/docker-client'))
    compose=['sh',str(root/'deployment/colima-compose.sh')]
else: compose=['docker','compose']
compose+=['-f',str(root/'docker-compose.prod.yml')]
result=subprocess.run(compose+['ps','-q'],check=True,capture_output=True,text=True,env=env)
ids=result.stdout.split();assert len(ids)==4,'Expected four running production services'
containers=json.loads(subprocess.run(['docker','inspect',*ids],check=True,capture_output=True,text=True,env=env).stdout)
keys={'POSTGRES_PASSWORD','DATABASE_URL','DB_POSTGRESDB_PASSWORD','N8N_ENCRYPTION_KEY','WORKFLOW_API_TOKEN','REVIEW_PASSWORD','ANTHROPIC_API_KEY','NVIDIA_API_KEY'}
for c in containers:
    host=c['HostConfig'];service=c['Config']['Labels']['com.docker.compose.service']
    assert c['Config']['User'].split(':')[0] not in {'','0','root'},service
    assert host['ReadonlyRootfs'] and 'ALL' in host['CapDrop'],service
    assert any('no-new-privileges' in value for value in host['SecurityOpt']),service
    assert host['Memory']>0 and host['NanoCpus']>0 and host['PidsLimit']>0,service
    assert host['LogConfig']['Config'].get('max-size')=='10m',service
    assert c['State']['Health']['Status']=='healthy',service
    declared={value.split('=',1)[0] for value in c['Config']['Env']}
    assert not declared & keys,(service,'plaintext credential in container configuration')
    mounts=[m for m in c['Mounts'] if m['Destination'].startswith('/run/secrets/')]
    assert mounts and all(not m['RW'] for m in mounts),service
    for ports in c['NetworkSettings']['Ports'].values():
        assert all(p['HostIp']=='127.0.0.1' for p in ports or []),service
    if service in {'fastapi','dashboard'}:
        subprocess.run(['docker','exec',c['Id'],'/bin/sh','-c','test ! -e /app/.env && test ! -e /app/.env.local && test ! -e /app/.secrets'],
            check=True,capture_output=True,env=env)
    print(service+': healthy; non-root; read-only root; mounted secrets; resource/log limits verified')
assert (root/'.secrets').stat().st_mode & 0o077==0
print('All four hardened services verified; credentials were not printed.')
