#!/usr/bin/env python3
"""Private PostgreSQL + retained-file backups and a disposable restore drill."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parent.parent
COUNTS="SELECT json_build_object('requests',(SELECT count(*) FROM public.invoice_requests),'invoices',(SELECT count(*) FROM public.invoices),'allocations',(SELECT count(*) FROM public.invoice_po_allocations),'audit_events',(SELECT count(*) FROM public.audit_logs))"


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['backup','verify'])
    parser.add_argument('--directory',type=Path)
    parser.add_argument('--compose-file',default='docker-compose.prod.yml')
    parser.add_argument('--project')
    args=parser.parse_args()
    # Select this workspace's dedicated daemon; ordinary Docker is the portable fallback.
    if (Path.home()/'.colima/invoice/docker.sock').is_socket():
        command=['sh',str(ROOT/'deployment/colima-compose.sh')]
    else: command=['docker','compose']
    command+=['-f',str(ROOT/args.compose_file)]
    if args.project: command+=['-p',args.project]
    def call(arguments,**kw):
        return subprocess.run(command+arguments,check=True,**kw)
    def sql(database,query):
        return call(['exec','-T','postgres','psql','-U','invoice','-d',database,'-At','-c',query],capture_output=True,text=True).stdout.strip()
    if args.action=='backup':
        directory=(args.directory or ROOT/'backups'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')).resolve()
        directory.mkdir(parents=True,mode=0o700,exist_ok=False);directory.chmod(0o700)
        manifest={'created_at':datetime.now(timezone.utc).isoformat(),'files':{},'counts':json.loads(sql('invoice_processor',COUNTS)),
                  'consistency':'Database snapshot plus retained files; pause new uploads/reviews for a coordinated backup.',
                  'secrets':'Encryption key and mounted credentials must be backed up separately and encrypted off-host.'}
        operations={'database.dump':['exec','-T','postgres','pg_dump','-U','invoice','-d','invoice_processor','-Fc','--no-owner','--no-acl'],
            'uploads.tar.gz':['exec','-T','fastapi','tar','-czf','-','-C','/app/uploads','.'],
            'n8n-data.tar.gz':['exec','-T','n8n','tar','-czf','-','-C','/home/node/.n8n','.']}
        for name,operation in operations.items():
            path=directory/name
            with path.open('xb') as stream:
                path.chmod(0o600);call(operation,stdout=stream)
            manifest['files'][name]={'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'bytes':path.stat().st_size}
        path=directory/'manifest.json';path.write_text(json.dumps(manifest,indent=2)+'\n');path.chmod(0o600)
        print(f'Created private backup: {directory}')
    else:
        if not args.directory: parser.error('--directory is required for verify')
        directory=args.directory.resolve();manifest=json.loads((directory/'manifest.json').read_text())
        for name,info in manifest['files'].items():
            if Path(name).name!=name: raise ValueError('Invalid backup filename')
            assert hashlib.sha256((directory/name).read_bytes()).hexdigest()==info['sha256'],name
        database='restore_check_'+uuid4().hex
        started=time.perf_counter()
        call(['exec','-T','postgres','createdb','-U','invoice',database])
        try:
            with (directory/'database.dump').open('rb') as stream:
                call(['exec','-T','postgres','pg_restore','-U','invoice','-d',database,'--no-owner','--no-acl','--exit-on-error'],stdin=stream)
            restored=json.loads(sql(database,COUNTS));assert restored==manifest['counts'],(restored,manifest['counts'])
            check={'verified_at':datetime.now(timezone.utc).isoformat(),'restore_seconds':time.perf_counter()-started,'counts':restored}
            out=directory/'restore-check.json';out.write_text(json.dumps(check,indent=2)+'\n');out.chmod(0o600)
            print('Restore drill passed; database counts and archive checksums match.')
        finally:
            call(['exec','-T','postgres','dropdb','-U','invoice',database])


if __name__=='__main__': main()
