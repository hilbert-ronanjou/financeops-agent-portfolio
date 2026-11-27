import uuid
import logging
import os
from typing import Literal
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from backend.data.models import Session, Record, Task, Run, Proposal, Review, Score, init_db, source_hash
from backend.data.seed import seed
from backend.domain.rules import dec, money, REVIEW_STATES
from backend.reconciliation.engine import reconcile, encode
from backend.agent.runtime import execute
from backend.evaluation.scorer import score

@asynccontextmanager
async def lifespan(app):
    init_db()
    with Session() as db: seed(db)
    yield
app=FastAPI(title='FinanceOps Agent · 本地模拟',lifespan=lifespan)

def session():
    with Session() as db:
        try: yield db; db.commit()
        except Exception: db.rollback(); raise

def role(x_role:str=Header(default='reader')):
    if x_role not in ['reader','investigator','reviewer','evaluator']: raise HTTPException(403,'角色无效')
    return x_role
def require(current,*allowed):
    if current not in allowed: raise HTTPException(403,'本地模拟角色无此权限')
def get(db,model,id):
    obj=db.get(model,id)
    if obj is None: raise HTTPException(404,'记录不存在：'+id)
    return obj
def ok(data): return {'data':data,'error':None}

@app.exception_handler(HTTPException)
async def http_error(_,e): return JSONResponse(status_code=e.status_code,content={'data':None,'error':{'code':e.status_code,'message':e.detail}})
@app.exception_handler(RequestValidationError)
async def validation_error(_,e): return JSONResponse(status_code=422,content={'data':None,'error':{'code':422,'message':'参数校验失败','details':str(e)}})
@app.exception_handler(ValueError)
async def value_error(_,e): return JSONResponse(status_code=409,content={'data':None,'error':{'code':409,'message':str(e)}})
@app.exception_handler(IntegrityError)
async def integrity_error(_,e): return JSONResponse(status_code=409,content={'data':None,'error':{'code':409,'message':'重复提交或约束冲突，请刷新后重试'}})
@app.exception_handler(Exception)
async def unexpected(_,e):
    logging.exception('FinanceOps request failed')
    return JSONResponse(status_code=500,content={'data':None,'error':{'code':500,'message':'内部错误，请查看服务日志'}})

@app.middleware('http')
async def local_write_guard(request:Request,call_next):
    origin=request.headers.get('origin')
    if request.method not in ['GET','HEAD','OPTIONS'] and origin and origin not in ['http://127.0.0.1:5173','http://localhost:5173','http://127.0.0.1:8000','http://localhost:8000']:
        return JSONResponse(status_code=403,content={'data':None,'error':{'code':403,'message':'仅允许本地工作台写入'}})
    return await call_next(request)

def invoice_rows(db):
    return [dict(reconcile(db,r),scope=r.scope,number=r.data['number']) for r in db.query(Record).filter_by(kind='invoice').order_by(Record.id)]

@app.get('/api/health')
def health(): return ok({'status':'ok','simulated':True,'mode':'offline','llm_verified':False})

@app.get('/api/overview')
def overview(db=Depends(session)):
    rows=invoice_rows(db); exceptions=[r for r in rows if r['issues'] or r['unknowns']]
    def counts(key): return {v:sum(r[key]==v for r in rows) for v in sorted(set(r[key] for r in rows))}
    monthly={}
    for r in rows:
        m=r['date'][:7]; b=monthly.setdefault(m,{'month':m,'invoices':0,'exceptions':0})
        b['invoices']+=1; b['exceptions']+=bool(r['issues'] or r['unknowns'])
    cats={}
    for r in exceptions:
        for c in r['issues']+r['unknowns']: cats[c]=cats.get(c,0)+1
    proposal_ids=[p.id for p in db.query(Proposal)]
    reviewed={r.proposal_id for r in db.query(Review)}
    return ok({'company':'华辰智造科技有限公司','invoice_count':len(rows),'po_count':db.query(Record).filter_by(kind='po').count(),'total_gross':str(sum((dec(r['gross']) for r in rows),dec('0'))),'exception_count':len(exceptions),'exposure':str(sum((dec(r['gross']) for r in exceptions),dec('0'))),'payment_counts':counts('payment_status'),'match_counts':counts('match_status'),'categories':cats,'trend':sorted(monthly.values(),key=lambda r:r['month']),'pending_reviews':sum(i not in reviewed for i in proposal_ids),'metric_note':'异常涉及金额按发票去重汇总含税额，仅为调查范围，非已确认损失；类别数量允许重叠。'})

@app.get('/api/invoices')
def invoices(category:str|None=None,payment:str|None=None,match:str|None=None,anomalies:bool=False,query:str='',page:int=Query(1,ge=1),size:int=Query(20,ge=1,le=200),db=Depends(session)):
    rows=invoice_rows(db)
    rows=[r for r in rows if (not category or category in r['issues']+r['unknowns']) and (not payment or payment==r['payment_status']) and (not match or match==r['match_status']) and (not anomalies or r['issues'] or r['unknowns']) and query.lower() in r['number'].lower()]
    return ok({'items':rows[(page-1)*size:page*size],'total':len(rows),'page':page,'size':size})

@app.get('/api/invoices/{id}')
def detail(id:str,db=Depends(session)):
    inv=get(db,Record,id)
    if inv.kind!='invoice': raise HTTPException(422,'非发票记录')
    chain=[encode(r) for r in db.query(Record).filter_by(scope=inv.scope) if inv.scope!='HISTORY' or r.id.startswith(id.removesuffix('-INV'))]
    return ok({'invoice':encode(inv),'reconciliation':reconcile(db,inv),'records':chain,'task_id':inv.scope if db.get(Task,inv.scope) else None})

@app.get('/api/evidence/{id}')
def evidence(id:str,db=Depends(session)): return ok(encode(get(db,Record,id)))

def serialize_run(db,r):
    return {'id':r.id,'task_id':r.task_id,'status':r.status,'mode':r.mode,'context':r.context,'trace':r.trace,'result':r.result,'duration_ms':r.duration_ms,'created_at':r.created_at,'proposals':[{'id':p.id,'invoice_id':p.invoice_id,'kind':p.kind,'data':p.data,'review':next(({'operator':v.operator,'decision':v.decision,'comment':v.comment,'created_at':v.created_at} for v in db.query(Review).filter_by(proposal_id=p.id)),None)} for p in db.query(Proposal).filter_by(run_id=r.id)]}

@app.get('/api/tasks')
def tasks(db=Depends(session)):
    return ok([{'id':t.id,'title':t.title,'goal':t.goal,'invoice_ids':t.invoice_ids,'latest_run':(lambda r: {'id':r.id,'status':r.status,'mode':r.mode,'duration_ms':r.duration_ms} if r else None)(db.query(Run).filter_by(task_id=t.id).order_by(Run.created_at.desc()).first())} for t in db.query(Task).order_by(Task.id)])

class Start(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_key:str=Field(min_length=8,max_length=100)
    mode:Literal['offline','llm']='offline'

def dispatch(db,task,body):
    if body.mode=='offline': return execute(db,task,body.request_key)
    if os.getenv('FINANCEOPS_LLM_ENABLED')!='true': raise HTTPException(409,'LLM 未授权启用；默认离线，不会调用模型')
    if not all(os.getenv(k) for k in ['FINANCEOPS_LLM_URL','FINANCEOPS_LLM_MODEL','FINANCEOPS_LLM_KEY']): raise HTTPException(409,'LLM 配置不完整')
    from backend.agent.model_runtime import execute_model
    from backend.agent.llm import CompatibleModel
    return execute_model(db,task,body.request_key,CompatibleModel())

@app.post('/api/tasks/{id}/run')
def start(id:str,body:Start,current=Depends(role),db=Depends(session)):
    require(current,'investigator'); t=get(db,Task,id)
    r=dispatch(db,t,body)
    return ok(serialize_run(db,r))

@app.get('/api/runs/{id}')
def run_detail(id:str,db=Depends(session)): return ok(serialize_run(db,get(db,Run,id)))

@app.get('/api/tasks/{id}/runs')
def task_runs(id:str,db=Depends(session)):
    get(db,Task,id)
    return ok([{'id':r.id,'status':r.status,'created_at':r.created_at} for r in db.query(Run).filter_by(task_id=id).order_by(Run.created_at.desc()).limit(100)])

class ReviewInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operator:str=Field(min_length=2,max_length=80)
    decision:str
    comment:str=Field(min_length=2,max_length=1000)

@app.post('/api/proposals/{id}/review')
def review(id:str,body:ReviewInput,current=Depends(role),db=Depends(session)):
    require(current,'reviewer'); get(db,Proposal,id)
    if body.decision not in REVIEW_STATES: raise HTTPException(422,'审核状态无效')
    old=db.query(Review).filter_by(proposal_id=id).first()
    if old:
        if (old.operator,old.decision,old.comment)!=(body.operator,body.decision,body.comment): raise HTTPException(409,'已审核，禁止覆盖历史')
        return ok({'id':old.id,'decision':old.decision})
    r=Review(id=str(uuid.uuid4()),proposal_id=id,**body.model_dump()); db.add(r); db.flush()
    return ok({'id':r.id,'decision':r.decision,'created_at':r.created_at})

@app.get('/api/evaluation')
def evaluations(current=Depends(role),db=Depends(session)):
    require(current,'evaluator')
    return ok([{'task_id':r.task_id,'run_id':r.id,'created_at':r.created_at,**s.data} for s in db.query(Score).all() if (r:=db.get(Run,s.run_id))])

@app.post('/api/evaluation/{id}/run')
def eval_run(id:str,body:Start,current=Depends(role),db=Depends(session)):
    require(current,'evaluator'); r=dispatch(db,get(db,Task,id),body)
    existing=db.get(Score,r.id)
    return ok({'run_id':r.id,**(existing.data if existing else score(db,r))})

def reset_task(db,id):
    get(db,Task,id)
    for r in db.query(Run).filter_by(task_id=id).all():
        for p in db.query(Proposal).filter_by(run_id=r.id).all():
            db.query(Review).filter_by(proposal_id=p.id).delete(); db.delete(p)
        db.query(Score).filter_by(run_id=r.id).delete(); db.flush(); db.delete(r)
    db.flush()

@app.post('/api/evaluation/{id}/reset')
def reset(id:str,current=Depends(role),db=Depends(session)):
    require(current,'evaluator'); before=source_hash(db); reset_task(db,id)
    return ok({'task_id':id,'source_unchanged':source_hash(db)==before})

@app.post('/api/evaluation/reset-all')
def reset_all(current=Depends(role),db=Depends(session)):
    require(current,'evaluator')
    for t in db.query(Task).all(): reset_task(db,t.id)
    return ok({'reset':True,'note':'只重置调查、建议、审核和评分；固定原始模拟数据不变'})

from backend.api.phase2 import router as phase2_router
app.include_router(phase2_router)

dist=Path(__file__).resolve().parents[2]/'frontend'/'dist'
if dist.exists(): app.mount('/',StaticFiles(directory=dist,html=True),name='frontend')
