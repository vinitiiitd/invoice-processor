from decimal import Decimal

import pytest
from sqlalchemy import select

from database import PurchaseOrder, TolerancePolicy
from match_decide import allocate_amounts, evaluate_tolerance
from tests.helpers import fixture_extraction, ingest, run, synthetic_extraction


@pytest.mark.parametrize('deviation,status',[
    ('-67','APPROVED'),('0','APPROVED'),('0.0001','APPROVED_WITH_NOTES'),
    ('2','APPROVED_WITH_NOTES'),('2.0001','NEEDS_REVIEW'),('3','NEEDS_REVIEW'),
    ('5','NEEDS_REVIEW'),('5.0001','REJECTED'),('6','REJECTED')])
def test_continuous_tolerance_boundaries(deviation,status):
    decision,requires_review = evaluate_tolerance(Decimal(deviation))
    assert decision == status
    assert requires_review == (status in {'NEEDS_REVIEW','REJECTED'})


def test_multi_po_tax_rounding_is_exact_and_deterministic():
    amounts = allocate_amounts({'c':Decimal(1),'b':Decimal(1),'a':Decimal(1)},Decimal('123.4567'))
    assert amounts == {'a':Decimal('41.1523'),'b':Decimal('41.1522'),'c':Decimal('41.1522')}
    assert sum(amounts.values()) == Decimal('123.4567')
    tiny = allocate_amounts({str(i):Decimal('0.0001') for i in range(100)},Decimal('0.0001'))
    assert min(tiny.values()) >= 0 and sum(tiny.values()) == Decimal('0.0001')


@pytest.mark.postgres
def test_split_po_cumulative_and_three_way_gate(decision_db):
    async def check():
        for suffix in 'ab':
            result = await ingest(decision_db,await fixture_extraction(f'inv_split_po_11{suffix}.pdf'))
            assert result.status == 'APPROVED'
        final = await ingest(decision_db,await fixture_extraction('inv_split_po_11c.pdf'))
        assert final.status == 'NEEDS_REVIEW'
        assert final.allocations[0].deviation_pct == Decimal('3')
        assert 'QUANTITY_EXCEEDS_RECEIVED' in {reason['code'] for reason in final.reasoning}
        assert not final.allocations[0].posted
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-008'))
            assert po.amount_invoiced_to_date == Decimal('6600')
    run(check())


@pytest.mark.postgres
def test_missing_po_inferred_and_fuzzy_reference_match(decision_db):
    async def check():
        inferred = await ingest(decision_db,await fixture_extraction('inv_missing_po_09.pdf'))
        assert inferred.status == 'APPROVED'
        assert inferred.allocations[0].po_number == 'PO-2026-006'
        exact = await ingest(decision_db,await synthetic_extraction('CASE',po='po-2026-002'))
        assert exact.status == 'APPROVED'
        assert 'PO_EXACT_MATCH' in {reason['code'] for reason in exact.reasoning}
        fuzzy = await ingest(decision_db,await synthetic_extraction('FUZZY',po='PO-2026-002A',quantity=2))
        assert fuzzy.status == 'APPROVED'
        assert 'PO_FUZZY_MATCH' in {reason['code'] for reason in fuzzy.reasoning}
    run(check())


@pytest.mark.postgres
def test_ambiguous_inference_needs_review(decision_db):
    async def check():
        result = await ingest(decision_db,await synthetic_extraction('AMBIGUOUS',po=None))
        assert result.status == 'NEEDS_REVIEW'
        assert not result.allocations
    run(check())


@pytest.mark.postgres
def test_multi_po_failure_posts_neither_allocation(decision_db):
    async def check():
        async with decision_db.sessions.begin() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-010'))
            po.status = 'CLOSED'
        result = await ingest(decision_db,await fixture_extraction('inv_multi_po_12.pdf'))
        assert result.status == 'NEEDS_REVIEW'
        assert len(result.allocations) == 2
        assert all(not allocation.posted for allocation in result.allocations)
        async with decision_db.sessions() as session:
            balances = (await session.scalars(select(PurchaseOrder.amount_invoiced_to_date).where(
                PurchaseOrder.po_number.in_(['PO-2026-009','PO-2026-010'])))).all()
            assert list(balances) == [Decimal(0),Decimal(0)]
    run(check())


@pytest.mark.postgres
def test_inactive_policy_fails_closed(decision_db):
    async def check():
        async with decision_db.sessions.begin() as session:
            policy = await session.scalar(select(TolerancePolicy).where(TolerancePolicy.tier=='EXACT'))
            policy.is_active = False
        result = await ingest(decision_db,await fixture_extraction('inv_perfect_01.pdf'))
        assert result.status == 'NEEDS_REVIEW'
        assert result.allocations[0].tier == 'UNCONFIGURED'
    run(check())
