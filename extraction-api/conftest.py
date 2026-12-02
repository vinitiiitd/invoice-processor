import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from database import Database, seed_fixtures


@pytest.fixture(autouse=True)
def no_unrequested_nvidia_calls(monkeypatch, request):
    if request.node.get_closest_marker('live_llm') is None:
        monkeypatch.delenv('NVIDIA_API_KEY', raising=False)


def pytest_addoption(parser):
    parser.addoption('--run-llm',action='store_true',default=False,
                     help='Allow the explicitly marked live Anthropic test to make a paid call.')
    parser.addoption('--url', default=None,
                     help='Run opt-in browser E2E checks against this fresh dashboard URL.')


def pytest_configure(config):
    target = config.getoption('--url')
    if target:
        from urllib.parse import urlsplit
        parsed = urlsplit(target)
        if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in {'', '/'}):
            raise pytest.UsageError('--url must be an http(s) dashboard origin without credentials')
        # Set before collection: the imported browser module computes its skip mark then.
        os.environ['DASHBOARD_URL'] = target.rstrip('/')
        os.environ['DASHBOARD_LIVE'] = '1'


@pytest.fixture
def decision_db(monkeypatch):
    """Real PostgreSQL, a separate schema per test, no data in existing schemas touched."""
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to run PostgreSQL integration/concurrency tests')
    admin = Database(url)
    schema = 'test_'+uuid4().hex
    scoped = make_url(url).update_query_dict({'options':f'-csearch_path={schema},public'})
    database = Database(scoped.render_as_string(hide_password=False))
    async def setup():
        async with admin.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA {schema}'))
        await database.bootstrap()
        async with database.sessions.begin() as session:
            await seed_fixtures(session)
    asyncio.run(setup())
    monkeypatch.setenv('DATABASE_URL',scoped.render_as_string(hide_password=False))
    try:
        yield database
    finally:
        async def cleanup():
            await database.engine.dispose()
            async with admin.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA {schema} CASCADE'))
            await admin.engine.dispose()
        asyncio.run(cleanup())
