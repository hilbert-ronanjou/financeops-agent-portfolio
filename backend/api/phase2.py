from pathlib import Path
import json
import sqlite3
import hashlib
from fastapi import APIRouter,Header,HTTPException,Query
from backend.evaluation.phase2_data import ROOT,verify_dataset
from backend.evaluation.phase2_runner import get_runs,readonly_engine
from backend.data.models import Record
from sqlalchemy.orm import Session

router=APIRouter(prefix='/api/phase2',tags=['Phase 2 · mock engineering evaluation'])

def authorize(role):
    if role!='evaluator':raise HTTPException(403,'Phase 2 评测需要本地模拟 evaluator 角色')

@router.get('/summary')
def summary(x_role:str=Header(default='reader')):
    authorize(x_role)
    if not (ROOT/'latest-batch.json').exists():return {'data':{'batch':None,'dataset':verify_dataset(ROOT) if (ROOT/'dataset-manifest.json').exists() else None,'summaries':[]},'error':None}
    batch=json.loads((ROOT/'latest-batch.json').read_text(encoding='utf8'));summaries=[]
    for key in ['dev_experiment','holdout_experiment']:
        summaries+=json.loads((ROOT/batch[key]/'summary.json').read_text(encoding='utf8'))
    return {'data':{'batch':batch,'dataset':verify_dataset(ROOT),'summaries':summaries},'error':None}

def public_row(r):
    return {k:r[k] for k in ['run_id','scenario_id','variant_id','experiment_id','split','mode','execution_status','termination_reason','assessment','metrics','context_strategy','dataset_hash','model_identifier']}

@router.get('/runs')
def runs(experiment:str|None=None,variant:str|None=None,split:str|None=None,page:int=Query(1,ge=1),size:int=Query(20,ge=1,le=200),x_role:str=Header(default='reader')):
    authorize(x_role)
    rows=[r for r in get_runs(ROOT,experiment) if (not variant or r['variant_id']==variant) and (not split or r['split']==split)]
    return {'data':{'items':[public_row(r) for r in rows[(page-1)*size:page*size]],'total':len(rows)},'error':None}

def find_run(id):
    if not (ROOT/'results.db').exists():raise HTTPException(404,'运行不存在')
    with sqlite3.connect(ROOT/'results.db') as c:
        row=c.execute('SELECT data FROM experiment_runs WHERE run_id=?',(id,)).fetchone()
    if not row:raise HTTPException(404,'运行不存在')
    return json.loads(row[0])

@router.get('/runs/{id}')
def run_detail(id:str,x_role:str=Header(default='reader')):
    authorize(x_role);return {'data':find_run(id),'error':None}

@router.get('/runs/{id}/evidence/{record_id}')
def evidence(id:str,record_id:str,x_role:str=Header(default='reader')):
    authorize(x_role);r=find_run(id)
    if record_id not in r['evidence_refs']:raise HTTPException(403,'证据不在本次运行引用范围内')
    engine=readonly_engine(ROOT/(r['split']+'.db'))
    try:
        with Session(engine) as db:
            source=db.get(Record,record_id)
            if not source or source.scope!=r['scenario_id']:raise HTTPException(403,'证据超出任务范围')
            return {'data':{'id':source.id,'kind':source.kind,**source.data},'error':None}
    finally:engine.dispose()

@router.post('/runs/{id}/reset')
def reset_run(id:str,x_role:str=Header(default='reader')):
    authorize(x_role);run=find_run(id)
    source=ROOT/(run['split']+'.db')
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    with sqlite3.connect(ROOT/'results.db') as c:c.execute('DELETE FROM experiment_runs WHERE run_id=?',(id,))
    return {'data':{'reset_run_id':id,'source_unchanged':before==hashlib.sha256(source.read_bytes()).hexdigest()},'error':None}
