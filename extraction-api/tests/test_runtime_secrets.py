from pathlib import Path

from fastapi.testclient import TestClient

from main import app
from runtime_secrets import load_secret_environment


def test_secret_files_and_database_password_are_loaded_without_logging(tmp_path,monkeypatch,capsys):
    token=tmp_path/'token';token.write_text('private-token\n')
    password=tmp_path/'password';password.write_text('p@ss/word\n')
    monkeypatch.setenv('WORKFLOW_API_TOKEN_FILE',str(token))
    monkeypatch.setenv('DATABASE_PASSWORD_FILE',str(password))
    monkeypatch.setenv('DATABASE_HOST','example-db')
    monkeypatch.setenv('WORKFLOW_API_TOKEN','old')
    monkeypatch.setenv('DATABASE_URL','old')
    load_secret_environment()
    import os
    assert os.environ['WORKFLOW_API_TOKEN']=='private-token'
    assert 'p%40ss%2Fword@example-db' in os.environ['DATABASE_URL']
    assert capsys.readouterr().out==''


def test_production_auth_rejects_core_reads_and_writes_before_database(monkeypatch):
    monkeypatch.setenv('INTERNAL_API_AUTH','required')
    monkeypatch.setenv('WORKFLOW_API_TOKEN','private-test-token')
    monkeypatch.delenv('DATABASE_URL',raising=False)
    client=TestClient(app)
    assert client.get('/health').status_code==200
    assert client.post('/extract',content=b'{}').status_code==401
    assert client.get('/requests/00000000-0000-4000-8000-000000000001').status_code==401
    assert client.get('/workflow/status/00000000-0000-4000-8000-000000000001').status_code==401
    assert client.post('/extract',json={},headers={'X-Workflow-Token':'private-test-token'}).status_code==422
