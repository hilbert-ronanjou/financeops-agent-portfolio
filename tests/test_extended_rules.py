from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from backend.data.models import Base,Record
from backend.domain.rules import line_totals
from backend.reconciliation.engine import reconcile

def fixture():
    e=create_engine('sqlite:///:memory:'); Base.metadata.create_all(e)
    db=Session(e)
    def put(id,kind,data,parent=None):
        r=Record(id=id,kind=kind,scope='local',parent_id=parent,data=data); db.add(r);db.flush();return r
    put('s','supplier',{'name':'模拟主体'})
    line={'sku':'A','qty':'10','price':'100.00','rate':'0.13',**line_totals('10','100','0.13')}
    put('po','po',{'supplier_id':'s','lines':[line]})
    put('gr','receipt',{'po_id':'po','supplier_id':'s','lines':[{'sku':'A','qty':'10'}]})
    invs=[]
    for n,qty in enumerate(['4','6']):
        l={**line,'qty':qty,**line_totals(qty,'100','0.13')}
        invs.append(put('i'+str(n),'invoice',{'supplier_id':'s','po_id':'po','date':'2026-01-01','lines':[l],**line_totals(qty,'100','0.13')}))
    put('pay','payment',{'supplier_id':'s','amount':'1130.00','date':'2026-01-01','reference':'one transfer'})
    for n,amount in enumerate(['452.00','678.00']):put('a'+str(n),'allocation',{'invoice_id':'i'+str(n),'payment_id':'pay','amount':amount,'confirmed':True})
    return db,invs,put

def test_multiple_invoices_one_po_and_mixed_payment():
    db,invs,_=fixture()
    try:
        for inv in invs:
            r=reconcile(db,inv)
            assert r['match_status']=='PASS' and r['payment_status']=='SETTLED'
            assert not r['duplicate_candidates']
    finally: db.close()

def test_cumulative_quantity_and_arithmetic():
    db,invs,_=fixture()
    try:
        d=invs[1].data; invs[1].data={**d,'lines':[{**d['lines'][0],'qty':'7'}]};db.flush()
        r=reconcile(db,invs[1]); assert 'QUANTITY_MISMATCH' in r['issues'] and 'ARITHMETIC_MISMATCH' in r['issues']
    finally: db.close()

def test_overallocation_not_silently_counted():
    db,invs,_=fixture()
    try:
        p=db.get(Record,'pay');p.data={**p.data,'amount':'1000.00'};db.flush()
        r=reconcile(db,invs[0]);assert r['payment_status']=='PENDING' and 'OVER_ALLOCATION' in r['unknowns']
    finally: db.close()
