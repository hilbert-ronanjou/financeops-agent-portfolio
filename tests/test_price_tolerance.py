import pytest
from backend.domain.rules import price_outside_tolerance, line_totals, dec, TOLERANCES
from backend.reconciliation.engine import reconcile
from backend.data.models import Record, Task, Answer
from test_extended_rules import fixture

@pytest.mark.parametrize('order,invoice,outside',[
    ('100','100',False),('100','100.99',False),('100','101',False),
    ('100','99',False),('100','99.01',False),
    ('100','101.000001',True),('100','98.999999',True),
    ('0','0',False),('0','0.000001',True),
    ('100','0',True),('0.01','0.0101',False),('0.01','0.010101',True),
])
def test_relative_price_boundaries(order,invoice,outside):
    assert TOLERANCES.price_relative == dec('0.01')
    assert price_outside_tolerance(invoice,order) is outside

@pytest.mark.parametrize('price,corrupt,price_issue',[
    ('101',None,False),('99',None,False),('101.01',None,True),
    ('98.99',None,True),('100.50','net',False),
    ('100.50','tax',False),('100.50','gross',False),
])
def test_reconciliation_keeps_arithmetic_independent(price,corrupt,price_issue):
    db,invoices,_=fixture()
    try:
        inv=invoices[0];old=inv.data
        totals=line_totals('4',price,'0.13')
        line={**old['lines'][0],'price':price,**totals}
        if corrupt: line[corrupt]=str(dec(line[corrupt])+dec('0.02'))
        inv.data={**old,**totals,'lines':[line]};db.flush()
        result=reconcile(db,inv)
        assert ('PRICE_MISMATCH' in result['issues']) is price_issue
        assert ('ARITHMETIC_MISMATCH' in result['issues']) is bool(corrupt)
    finally: db.close()

def test_t03_fixture_and_private_oracle_are_consistent(db):
    task=db.get(Task,'T03')
    for id in task.invoice_ids:
        invoice=db.get(Record,id);po=db.get(Record,invoice.data['po_id'])
        ip=dec(invoice.data['lines'][0]['price']);op=dec(po.data['lines'][0]['price'])
        # Independent test expectation, not a call to the reconciliation predicate.
        assert ip==op*dec('1.02') and abs(ip-op)>abs(op)*dec('0.01')
        assert invoice.data['gross']==line_totals('10',str(ip),'0.13')['gross']
        expected=db.get(Answer,task.id).data[id]
        assert expected['issues']==['PRICE_MISMATCH'] and expected['match_status']=='FAIL'
        assert expected['gross']==invoice.data['gross']
        result=reconcile(db,invoice)
        assert result['issues']==expected['issues'] and result['payment_status']=='SETTLED'
