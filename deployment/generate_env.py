#!/usr/bin/env python3
"""Create local development secrets once. Existing .env files are never overwritten."""
from pathlib import Path
import secrets

destination = Path(__file__).resolve().parents[1]/'.env'
values = {'POSTGRES_PASSWORD':secrets.token_hex(24),'N8N_ENCRYPTION_KEY':secrets.token_hex(32),
          'WORKFLOW_API_TOKEN':secrets.token_hex(32),'REVIEW_PASSWORD':secrets.token_urlsafe(18)}
with destination.open('x') as stream:
    destination.chmod(0o600)
    for key,value in values.items():
        stream.write(key+'='+value+'\n')
print('Created private .env. Reviewer username: reviewer. Read REVIEW_PASSWORD locally to sign in.')
