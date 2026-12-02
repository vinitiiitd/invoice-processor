"""Async PostgreSQL mappings and transaction primitives.

DATABASE_SCHEMA.sql is authoritative: bootstrap it, never metadata.create_all().
Each concurrent operation owns a separate AsyncSession and whole transaction.
"""
import asyncio
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import random
from uuid import UUID, uuid4

from sqlalchemy import (Boolean, Computed, Date, DateTime, ForeignKey, Integer,
                        Numeric, String, Text, UniqueConstraint, func, select, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import NullPool


class DecisionError(Exception):
    def __init__(self, code, message, status_code=409, details=None):
        self.code, self.message, self.status_code = code, message, status_code
        self.details = details or {}
        super().__init__(message)


class Base(DeclarativeBase):
    pass


class Identified:
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),primary_key=True,default=uuid4)


class Created:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())


class Updated:
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())


class Invoice(Identified,Created,Updated,Base):
    __tablename__ = 'invoices'
    __table_args__ = (UniqueConstraint('vendor_id','normalized_invoice_number',name='uq_vendor_invoice'),)
    request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),unique=True)
    file_hash: Mapped[str] = mapped_column(Text)
    vendor_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    normalized_invoice_number: Mapped[str] = mapped_column(Text,Computed('normalize_invoice_number(invoice_number)'))
    invoice_number: Mapped[str] = mapped_column(String(100))
    invoice_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(19,4))
    tax: Mapped[Decimal] = mapped_column(Numeric(19,4))
    total: Mapped[Decimal] = mapped_column(Numeric(19,4))
    po_number: Mapped[str | None] = mapped_column(String(50))
    line_items: Mapped[list] = mapped_column(JSONB,default=list)
    status: Mapped[str] = mapped_column(String(30),default='PENDING')
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4,3))
    extraction_method: Mapped[str | None] = mapped_column(String(40))
    business_validation_passed: Mapped[bool] = mapped_column(Boolean,default=False)
    requires_review: Mapped[bool] = mapped_column(Boolean,default=False)
    escalation_path: Mapped[str | None] = mapped_column(Text)
    decision_reasons: Mapped[list] = mapped_column(JSONB,default=list)
    revision: Mapped[int] = mapped_column(Integer,default=1)


class PurchaseOrder(Identified,Created,Updated,Base):
    __tablename__ = 'purchase_orders'
    po_number: Mapped[str] = mapped_column(String(50),unique=True)
    vendor_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    vendor_name: Mapped[str] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(30),default='OPEN')
    amount_authorized: Mapped[Decimal] = mapped_column(Numeric(19,4))
    amount_invoiced_to_date: Mapped[Decimal] = mapped_column(Numeric(19,4),default=Decimal(0))
    tolerance_pct: Mapped[Decimal] = mapped_column(Numeric(5,2),default=Decimal(2))


class POLineItem(Identified,Created,Base):
    __tablename__ = 'po_line_items'
    __table_args__ = (UniqueConstraint('po_id','line_num',name='uq_po_line'),)
    po_id: Mapped[UUID] = mapped_column(ForeignKey('purchase_orders.id'))
    line_num: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(500))
    qty_ordered: Mapped[Decimal] = mapped_column(Numeric(19,4))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(19,4))
    qty_received: Mapped[Decimal] = mapped_column(Numeric(19,4),default=Decimal(0))
    qty_invoiced: Mapped[Decimal] = mapped_column(Numeric(19,4),default=Decimal(0))


class GoodsReceipt(Identified,Created,Base):
    __tablename__ = 'goods_receipts'
    gr_number: Mapped[str] = mapped_column(String(50),unique=True)
    po_id: Mapped[UUID] = mapped_column(ForeignKey('purchase_orders.id'))
    received_date: Mapped[date] = mapped_column(Date)
    line_items: Mapped[list] = mapped_column(JSONB)


class AuditLog(Identified,Created,Base):
    __tablename__ = 'audit_logs'
    invoice_id: Mapped[UUID | None] = mapped_column(ForeignKey('invoices.id'))
    request_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    event_id: Mapped[str | None] = mapped_column(String(200),unique=True)
    stage: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(50))
    before_json: Mapped[dict | None] = mapped_column(JSONB)
    after_json: Mapped[dict | None] = mapped_column(JSONB)
    user_id: Mapped[str | None] = mapped_column(String(100))


class TolerancePolicy(Identified,Created,Base):
    __tablename__ = 'tolerance_policies'
    tier: Mapped[str] = mapped_column(String(30),unique=True)
    min_deviation_pct: Mapped[Decimal] = mapped_column(Numeric)
    max_deviation_pct: Mapped[Decimal | None] = mapped_column(Numeric)
    decision: Mapped[str] = mapped_column(String(30))
    requires_review: Mapped[bool] = mapped_column(Boolean)
    is_active: Mapped[bool] = mapped_column(Boolean,default=True)


class InvoiceRequest(Created,Updated,Base):
    __tablename__ = 'invoice_requests'
    request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),primary_key=True)
    file_hash: Mapped[str] = mapped_column(Text)
    invoice_id: Mapped[UUID | None] = mapped_column(ForeignKey('invoices.id'))
    status: Mapped[str] = mapped_column(String(30),default='PROCESSING')
    response_json: Mapped[dict | None] = mapped_column(JSONB)


class DuplicateConflict(Identified,Created,Base):
    __tablename__ = 'duplicate_conflicts'
    request_id: Mapped[UUID] = mapped_column(ForeignKey('invoice_requests.request_id'))
    invoice_id: Mapped[UUID | None] = mapped_column(ForeignKey('invoices.id'))
    existing_invoice_id: Mapped[UUID] = mapped_column(ForeignKey('invoices.id'))
    conflict_type: Mapped[str] = mapped_column(String(30))
    conflict_detail: Mapped[dict | None] = mapped_column(JSONB)
    resolved: Mapped[bool] = mapped_column(Boolean,default=False)
    resolved_by: Mapped[str | None] = mapped_column(String(100))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExtractionRecord(Identified,Created,Base):
    __tablename__ = 'extraction_results'
    invoice_id: Mapped[UUID] = mapped_column(ForeignKey('invoices.id'))
    method: Mapped[str] = mapped_column(String(40))
    raw_text: Mapped[str | None] = mapped_column(Text)
    structured_json: Mapped[dict | None] = mapped_column(JSONB)
    confidence_signals: Mapped[dict | None] = mapped_column(JSONB)
    processing_time_ms: Mapped[int] = mapped_column(Integer)


class ReviewAction(Identified,Created,Base):
    __tablename__ = 'review_actions'
    invoice_id: Mapped[UUID] = mapped_column(ForeignKey('invoices.id'))
    reviewer_id: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer)
    field_changed: Mapped[str] = mapped_column(String(100))
    old_value: Mapped[object | None] = mapped_column(JSONB)
    new_value: Mapped[object | None] = mapped_column(JSONB)
    comment: Mapped[str | None] = mapped_column(Text)


class InvoicePOAllocation(Base):
    __tablename__ = 'invoice_po_allocations'
    invoice_id: Mapped[UUID] = mapped_column(ForeignKey('invoices.id'),primary_key=True)
    po_id: Mapped[UUID] = mapped_column(ForeignKey('purchase_orders.id'),primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(19,4))
    line_quantities: Mapped[list] = mapped_column(JSONB,default=list)


class WorkflowNotification(Identified,Created,Base):
    __tablename__ = 'workflow_notifications'
    __table_args__ = (UniqueConstraint('request_id','revision','status',name='uq_workflow_notification'),)
    request_id: Mapped[UUID] = mapped_column(ForeignKey('invoice_requests.request_id'))
    revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict] = mapped_column(JSONB)


class ApprovedVendor(Base):
    __tablename__ = 'approved_vendor_overrides'
    vendor_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    name_key: Mapped[str] = mapped_column(Text, unique=True)
    policy: Mapped[dict] = mapped_column(JSONB)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


async def master_vendors(db):
    from config import reference_vendors
    merged = {v['vendor_id']: v for v in reference_vendors()}
    for policy in (await db.scalars(select(ApprovedVendor.policy))).all():
        merged[policy['vendor_id']] = policy
    return list(merged.values())


async def live_reference_data(db):
    vendors = await master_vendors(db)
    rows = await db.execute(select(PurchaseOrder.po_number, PurchaseOrder.vendor_id,
                                   PurchaseOrder.currency, POLineItem.description)
                            .outerjoin(POLineItem, POLineItem.po_id == PurchaseOrder.id))
    orders = {}
    for number, vendor_id, currency, description in rows:
        order = orders.setdefault(number, {'po_number': number, 'vendor_id': str(vendor_id),
                                           'currency': currency, 'line_items': []})
        if description is not None:
            order['line_items'].append({'description': description})
    return vendors, list(orders.values())


class Database:
    def __init__(self,url):
        if url.startswith('postgresql://'):
            url = url.replace('postgresql://','postgresql+psycopg://',1)
        if not url.startswith('postgresql+psycopg://'):
            raise ValueError('Use a PostgreSQL psycopg URL; SQLite cannot implement these locks.')
        self.engine = create_async_engine(url,isolation_level='SERIALIZABLE',poolclass=NullPool)
        self.sessions = async_sessionmaker(self.engine,expire_on_commit=False,autoflush=False)

    async def bootstrap(self):
        schema = (Path(__file__).resolve().parent.parent/'DATABASE_SCHEMA.sql').read_text()
        schema = schema.removeprefix('BEGIN;').removesuffix('\n').removesuffix('COMMIT;')
        async with self.engine.begin() as connection:
            await connection.exec_driver_sql(schema)


@lru_cache(maxsize=4)
def configured_database(url):
    return Database(url)


async def get_db():
    url = os.getenv('DATABASE_URL')
    if not url:
        raise DecisionError('DATABASE_NOT_CONFIGURED','Set DATABASE_URL to enable decisions.',503)
    async with configured_database(url).sessions() as session:
        yield session


async def advisory_lock(db: AsyncSession, namespace: str):
    key = int.from_bytes(hashlib.sha256(namespace.encode()).digest()[:8],signed=True)
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':key})


async def lock_purchase_orders(db, ids):
    return list((await db.scalars(select(PurchaseOrder).where(PurchaseOrder.id.in_(ids))
        .order_by(PurchaseOrder.id).with_for_update().execution_options(populate_existing=True))).all())


async def transaction(db, operation, attempts=20, request_lifecycle=False):
    """Retry a complete unit of work with a fresh snapshot after 40001/40P01.

    A unique-key race also restarts once the winner becomes visible. Persistent
    unrelated constraint errors are surfaced rather than replayed indefinitely.
    """
    for attempt in range(attempts):
        try:
            async with db.begin():
                if request_lifecycle:
                    # A lease touches one UUID, protected by its advisory + row
                    # locks. It needs fresh row reads, not cross-request SSI.
                    await db.execute(text('SET TRANSACTION ISOLATION LEVEL READ COMMITTED'))
                await db.execute(text("SET LOCAL lock_timeout = '5s'"))
                await db.execute(text("SET LOCAL statement_timeout = '15s'"))
                return await operation(db)
        except DBAPIError as error:
            code = getattr(error.orig,'sqlstate',None)
            if code == '23505' and getattr(getattr(error.orig,'diag',None),'constraint_name',None) not in {
                    'invoices_request_id_key','uq_vendor_invoice','invoice_requests_pkey'}:
                raise
            if code not in {'40001','40P01','23505'}:
                if code in {'55P03','57014'}:
                    raise DecisionError('DATABASE_BUSY','Database lock or statement timed out.',503) from error
                raise
            if attempt == attempts-1:
                raise DecisionError('TRANSACTION_RETRY_EXHAUSTED','Retry the request.',503) from error
            # Row-lock contention normally clears in milliseconds. Long exponential
            # sleeps dominated short invoice batches; retain bounded jitter and a
            # larger retry budget without relaxing SERIALIZABLE or any locks.
            cap = 0.05 if code == '40001' else 0.5
            await asyncio.sleep(random.uniform(0.005,min(cap,0.01*2**attempt)))


async def seed_fixtures(db, directory=None):
    import json
    directory = Path(directory or Path(__file__).resolve().parent/'test_fixtures')
    for record in json.loads((directory/'po_dataset.json').read_text()):
        record = dict(record)
        lines = record.pop('line_items')
        record['id'],record['vendor_id'] = UUID(record['id']),UUID(record['vendor_id'])
        db.add(PurchaseOrder(**record))
        await db.flush()
        for line in lines:
            db.add(POLineItem(po_id=record['id'],**line))
    for record in json.loads((directory/'gr_dataset.json').read_text()):
        record = dict(record)
        record['id'],record['po_id'] = UUID(record['id']),UUID(record['po_id'])
        record['received_date'] = date.fromisoformat(record['received_date'])
        db.add(GoodsReceipt(**record))
    await db.flush()


if __name__ == '__main__':
    from runtime_secrets import load_secret_environment
    load_secret_environment()
    import argparse
    parser = argparse.ArgumentParser(description='Initialize a fresh PostgreSQL database from the SQL bootstrap.')
    parser.add_argument('--init',action='store_true')
    parser.add_argument('--seed',action='store_true',help='Load demo POs and receipts exactly once')
    args = parser.parse_args()
    async def main():
        database = Database(os.environ['DATABASE_URL'])
        if args.init:
            await database.bootstrap()
        if args.seed:
            async with database.sessions.begin() as session:
                await seed_fixtures(session)
        await database.engine.dispose()
    asyncio.run(main())
