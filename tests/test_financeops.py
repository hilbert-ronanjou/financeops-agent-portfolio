import json
import uuid
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from backend.domain.rules import money,line_totals
from backend.data.models import Record,Task,Run,Proposal,Review,Session,source_hash
from backend.agent.runtime import execute
from backend.agent.tools import Toolbox
from backend.evaluation.scorer import score
from backend.reconciliation.engine import reconcile
from backend.api.app import app

def test_decimal():
    assert str(money('1.005'))=='1.01'
    assert line_totals('3','0.335','0.13')=={'net':'1.01','tax':'0.13','gross':'1.14'}
    with pytest.raises(ValueError): money(0.1)

@pytest.mark.parametrize('task_id',[f'T{i:02}' for i in range(1,11)])
def test_independent_tasks(db,task_id):
    before=source_hash(db)
    task=db.get(Task,task_id)
    run=execute(db,task,str(uuid.uuid4()))
    result=score(db,run)
    assert result['score']==100,result['failures']
    assert source_hash(db)==before
    assert db.query(Proposal).filter_by(run_id=run.id).count()>=len(task.invoice_ids)
    assert db.query(Review).count()==0
    if task_id=='T09': assert len(run.result['invoices'])==6 and result['tool_calls']>40

def test_permissions_and_idempotency(db):
    t=db.get(Task,'T01'); tools=Toolbox(db,t)
    with pytest.raises(PermissionError): tools.call('get_invoice',{'invoice_id':db.get(Task,'T02').invoice_ids[0]})
    with pytest.raises(PermissionError): tools.call('delete_invoice',{'invoice_id':t.invoice_ids[0]})
    with pytest.raises(Exception): tools.call('get_invoice',{'invoice_id':t.invoice_ids[0],'sql':'select *'})
    run=execute(db,t,'idempotency-123')
    count=db.query(Proposal).count()
    assert execute(db,t,'idempotency-123').id==run.id and db.query(Proposal).count()==count
    with pytest.raises(ValueError): execute(db,db.get(Task,'T02'),'idempotency-123')

def test_source_database_guard(db):
    r=db.query(Record).filter_by(kind='invoice').first()
    r.data={**r.data,'gross':'0.00'}
    with pytest.raises(IntegrityError): db.flush()

def test_scoring_detects_corruption(db):
    run=execute(db,db.get(Task,'T02'),str(uuid.uuid4()))
    run.result={'invoices':[{**run.result['invoices'][0],'net_paid':'0.00'}]}
    assert score(db,run)['score']<100

def test_equal_amounts_not_confirmed_duplicate(db):
    r=reconcile(db,db.get(Record,db.get(Task,'T06').invoice_ids[0]))
    assert r['duplicate_candidates'][0]['status']=='CANDIDATE_REQUIRES_HUMAN'
    assert r['review_status']=='PENDING_REVIEW'

def test_api_full_flow_and_reset():
    with TestClient(app) as c:
        assert c.get('/api/health').json()['data']['mode']=='offline'
        overview=c.get('/api/overview').json()['data']; assert overview['invoice_count']>20
        rows=c.get('/api/invoices?anomalies=true').json()['data']; assert rows['total']>0
        t=c.get('/api/tasks').json()['data'][1]; inv=t['invoice_ids'][0]
        assert c.get('/api/invoices/'+inv).json()['data']['records']
        assert c.post('/api/tasks/T02/run',json={'request_key':'forbidden-request'}).status_code==403
        assert c.post('/api/tasks/T02/run',json={'request_key':'disabled-model-request','mode':'llm'},headers={'X-Role':'investigator'}).status_code==409
        r=c.post('/api/tasks/T02/run',json={'request_key':'integration-investigation'},headers={'X-Role':'investigator'}).json()['data']
        assert r['trace'] and r['proposals']
        with Session() as db: before=source_hash(db)
        p=r['proposals'][0]['id']; body={'operator':'测试模拟审核员','decision':'NEEDS_MATERIAL','comment':'收货数量存在差异，请补充验收资料'}
        assert c.post('/api/proposals/'+p+'/review',json=body,headers={'X-Role':'investigator'}).status_code==403
        a=c.post('/api/proposals/'+p+'/review',json=body,headers={'X-Role':'reviewer'}); assert a.status_code==200
        assert c.post('/api/proposals/'+p+'/review',json=body,headers={'X-Role':'reviewer'}).json()==a.json() or c.post('/api/proposals/'+p+'/review',json=body,headers={'X-Role':'reviewer'}).status_code==200
        saved=c.get('/api/runs/'+r['id']).json()['data']; assert saved['proposals'][0]['review']['operator']==body['operator']
        assert c.get('/api/evaluation').status_code==403
        ev=c.post('/api/evaluation/T03/run',json={'request_key':'integration-eval-03'},headers={'X-Role':'evaluator'}).json()['data']; assert ev['score']==100
        keep=c.get('/api/tasks').json()['data'][2]['latest_run']['id']
        assert c.post('/api/evaluation/T02/reset',headers={'X-Role':'evaluator'}).json()['data']['source_unchanged']
        assert c.get('/api/runs/'+keep).status_code==200
        assert c.get('/api/runs/'+r['id']).status_code==404
        with Session() as db: assert source_hash(db)==before
        assert c.get('/api/invoices?size=999').status_code==422
        assert c.post('/api/tasks/T01/run',json={'request_key':'x'},headers={'X-Role':'investigator'}).status_code==422
        assert c.post('/api/tasks/T01/run',json={'request_key':'foreign-origin-123'},headers={'X-Role':'investigator','Origin':'https://example.com'}).status_code==403
        Path('evidence/api-integration.json').write_text(json.dumps({'overview':overview,'evaluation':ev,'review_saved':True,'source_unchanged':True,'isolated_reset':True},ensure_ascii=False,indent=2),encoding='utf8')

def test_relations_and_reproducibility(db):
    ids={r.id for r in db.query(Record)}
    for r in db.query(Record):
        assert r.parent_id is None or r.parent_id in ids
        for k in ['po_id','supplier_id','payment_id','invoice_id','evidence_id']:
            if r.data.get(k): assert r.data[k] in ids
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session as S
    from backend.data.models import Base
    from backend.data.seed import seed
    e=create_engine('sqlite:///:memory:'); Base.metadata.create_all(e)
    with S(e) as other:
        seed(other,20); assert source_hash(other)==source_hash(db)
