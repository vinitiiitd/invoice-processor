from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select

from database import Base, InvoiceRequest, PurchaseOrder, lock_purchase_orders, transaction
from tests.helpers import run

pytestmark = pytest.mark.postgres


def test_tables_and_session_match_authoritative_schema(decision_db):
    async def check():
        async with decision_db.engine.connect() as connection:
            def inspect_schema(sync):
                inspector = inspect(sync)
                for table in Base.metadata.sorted_tables:
                    actual = {column['name'] for column in inspector.get_columns(table.name)}
                    assert set(table.columns.keys()) == actual,table.name
            await connection.run_sync(inspect_schema)
        async with decision_db.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(PurchaseOrder)) == 15
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_authorized == Decimal('1000')
    run(check())


def test_transaction_rolls_back_all_changes(decision_db):
    async def check():
        async with decision_db.sessions() as session:
            async def fail(db):
                po = await db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
                po.amount_invoiced_to_date = Decimal('999')
                await db.flush()
                raise ValueError('test rollback')
            with pytest.raises(ValueError):
                await transaction(session,fail)
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_invoiced_to_date == 0
    run(check())


def test_row_lock_blocks_an_independent_connection(decision_db):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    async def check():
        async with decision_db.sessions() as first,decision_db.sessions() as second:
            async with first.begin():
                po_id = await first.scalar(select(PurchaseOrder.id).where(PurchaseOrder.po_number=='PO-2026-002'))
                await lock_purchase_orders(first,[po_id])
                with pytest.raises(DBAPIError) as caught:
                    async with second.begin():
                        await second.execute(text("SET LOCAL lock_timeout='100ms'"))
                        await lock_purchase_orders(second,[po_id])
                assert caught.value.orig.sqlstate == '55P03'
    run(check())


def test_python_and_postgresql_business_key_normalization_agree(decision_db):
    from sqlalchemy import text
    from duplicate_detect import normalize
    async def check():
        async with decision_db.sessions() as session:
            for value in ('inv_001/26','INV 001','ß','ı','i̇','inv-é-1'):
                actual = await session.scalar(text('SELECT normalize_invoice_number(:value)'),{'value':value})
                assert actual == normalize(value),value
    run(check())


def test_lease_isolation_does_not_leak_into_business_transactions(decision_db):
    import asyncio
    from sqlalchemy import text
    from database import transaction
    async def check():
        async with decision_db.sessions() as db:
            async def isolation(session): return await session.scalar(text('SHOW transaction_isolation'))
            assert await transaction(db,isolation,request_lifecycle=True)=='read committed'
            assert await transaction(db,isolation)=='serializable'
    asyncio.run(check())
