"""Shared phase2 execution boundary; original finance engine is not changed."""
import json
import time
import uuid
import multiprocessing as mp
from dataclasses import dataclass,asdict
from copy import deepcopy
from pydantic import BaseModel,ConfigDict
from backend.data.models import now
from backend.agent import protocol_telemetry as telemetry
from backend.agent.phase2_context import select_context,estimated_tokens,FeedbackMock

@dataclass(frozen=True)
class Budget:
    max_rounds:int=100
    max_tools:int=120
    tools_per_round:int=1
    tool_timeout_seconds:float=3
    retries:int=1
    no_progress_limit:int=2
    input_tokens_per_request:int=80000
    output_tokens_per_request:int=2000
    input_tokens_total:int=2000000
    output_tokens_total:int=20000
    max_model_requests:int=100
    max_paid_requests:int=0
    max_cost:str='0.00'
    max_batch_cost:str='0.00'
    total_seconds:float=45

VARIANTS={'B0':{'harness':'rule','context':'none'},'B1':{'harness':'simple','context':'full'},'V1':{'harness':'enhanced','context':'full'},'V2':{'harness':'enhanced','context':'structured'}}

class Action(BaseModel):
    model_config=ConfigDict(extra='forbid')
    tool:str|None=None
    args:dict|None=None
    stop:bool=False
    note:str|None=None

def tool_worker(pipe,path,scenario):
    # Process isolation gives a real wall-clock timeout and no late DB writes.
    from sqlalchemy import create_engine,event
    from sqlalchemy.orm import Session
    from backend.data.models import Task
    from backend.agent.tools import Toolbox
    engine=create_engine('sqlite:///file:'+path.replace('\\','/')+'?mode=ro&uri=true')
    queries=[0]
    event.listen(engine,'before_cursor_execute',lambda *a:queries.__setitem__(0,queries[0]+1))
    with Session(engine) as db:
        box=Toolbox(db,db.get(Task,scenario))
        while True:
            try:request=pipe.recv()
            except EOFError:break
            if request is None:break
            name,args,fault=request;before=queries[0]
            try:
                if fault=='timeout':time.sleep(10)
                if fault=='transient':raise ConnectionError('INJECTED_TRANSIENT')
                if fault=='empty':result={'data':[],'evidence_refs':[]}
                elif fault=='conflict':result={'data':{'conflict':True},'evidence_refs':[]}
                else:result=box.call(name,args)
                pipe.send({'output':result,'error':None,'queries':queries[0]-before})
            except Exception as e:
                category='SCOPE_DENIED' if isinstance(e,PermissionError) else 'TRANSIENT' if isinstance(e,ConnectionError) else 'INVALID_ARGUMENT' if isinstance(e,ValueError) else 'TOOL_FAILURE'
                pipe.send({'output':None,'error':category,'queries':queries[0]-before})
    engine.dispose();pipe.close()

class ToolProcess:
    def __init__(self,path,scenario):self.path,self.scenario=path,scenario;self.process=None
    def start(self):
        parent,child=mp.Pipe();self.pipe=parent
        self.process=mp.Process(target=tool_worker,args=(child,str(self.path),self.scenario),daemon=True);self.process.start();child.close()
    def call(self,name,args,timeout,fault=None):
        if self.process is None:self.start()
        self.pipe.send((name,args,fault))
        if not self.pipe.poll(timeout):self.close();return {'output':None,'error':'TIMEOUT','queries':0}
        return self.pipe.recv()
    def close(self):
        if self.process:
            if self.process.is_alive():self.process.terminate()
            self.process.join(timeout=2);self.pipe.close();self.process=None

def run_agent(path,task,variant,experiment,budget=Budget(),recovery=True,fault=None,model=None):
    if variant not in ['B1','V1','V2']:raise ValueError('Use rule runner for B0')
    started=time.perf_counter();cfg=VARIANTS[variant];enhanced=cfg['harness']=='enhanced'
    state={'run_id':str(uuid.uuid4()),'scenario_id':task.id,'variant_id':variant,'experiment_id':experiment,'goal':task.goal,'invoice_ids':list(task.invoice_ids),'plan':{i:['get_invoice','get_purchase_order','get_receipts','get_payment_records','run_three_way_match','calculate_payment_balance','get_evidence'] for i in task.invoice_ids},'plan_history':[],'confirmed_facts':[],'hypotheses':[],'evidence_refs':[],'completed_steps':[],'pending_questions':[],'progress':{'completed':[],'unresolved':[]},'tool_history':[],'execution_status':'RUNNING','termination_reason':None,'metrics':{},'proposals':[],'mode':'MOCK_MODEL','trace':[],'contexts':[],'budget':asdict(budget)}
    trace=state['trace'];model=model or FeedbackMock();worker=ToolProcess(path,task.id)
    telemetry.bind_run(model, state['run_id'])
    metrics={'tool_calls':0,'repeated_calls':0,'plan_revisions':0,'rounds':0,'tool_errors':0,'recoveries':0,'sql_queries':0,'input_tokens_estimated':0,'output_tokens_estimated':0,'max_context_bytes':0,'context_exceeded':0,'external_paid_calls':0,'actual_external_cost':'0.00','estimated_external_cost':'0.00','real_model_tokens':None,'real_model_latency':None,'model_errors':0,'context_clipped':0}
    seen={};errors={};observed={};balances={};used_fault=False
    def event(action,**values):trace.append({'step':len(trace)+1,'time':now(),'action':action,**values})
    def stop(status,reason):state['execution_status']=status;state['termination_reason']=reason
    def refresh_progress(i):
        names=observed.get(i,set());fact=balances.get(i)
        if fact and {'get_invoice','run_three_way_match','get_evidence'}.issubset(names):
            needed=set()
            invoice=next((h['output']['data'] for h in state['tool_history'] if h['tool']=='get_invoice' and h['args']['invoice_id']==i and not h['error']),{})
            if not invoice.get('supplier_id'):needed.add('search_supplier_aliases')
            if fact['payment_status']=='PENDING' or fact['duplicate_candidates']:needed.add('search_bank_transactions')
            if fact['paid']!='0.00':needed.add('get_refund_records')
            if needed.issubset(names) and i not in state['progress']['completed']:
                state['progress']['completed'].append(i)
                if fact['unknowns']:state['progress']['unresolved'].append(i)
    event('PLAN',plan=deepcopy(state['plan']))
    try:
        while state['execution_status']=='RUNNING':
            if time.perf_counter()-started>=budget.total_seconds:stop('BUDGET_EXHAUSTED','TOTAL_TIME');break
            if metrics['rounds']>=min(budget.max_rounds,budget.max_model_requests):stop('BUDGET_EXHAUSTED','ROUND_LIMIT');break
            context=select_context(state,cfg['context']);tokens=estimated_tokens(context);raw=json.dumps(context,ensure_ascii=False)
            metrics['max_context_bytes']=max(metrics['max_context_bytes'],len(raw.encode()))
            if tokens>budget.input_tokens_per_request or metrics['input_tokens_estimated']+tokens>budget.input_tokens_total:
                metrics['context_exceeded']+=1;stop('BUDGET_EXHAUSTED','CONTEXT_LIMIT');break
            state['contexts'].append({'round':metrics['rounds']+1,'strategy':cfg['context'],'bytes':len(raw.encode()),'tokens_estimated':tokens,'provided':context})
            metrics['input_tokens_estimated']+=tokens;metrics['rounds']+=1
            try:action=Action.model_validate(model.next_action(context)).model_dump()
            except Exception:metrics['model_errors']+=1;stop('FAILED','MODEL_FAILURE');break
            out_tokens=estimated_tokens(action);metrics['output_tokens_estimated']+=out_tokens
            if out_tokens>budget.output_tokens_per_request or metrics['output_tokens_estimated']>budget.output_tokens_total:stop('BUDGET_EXHAUSTED','OUTPUT_LIMIT');break
            event('DECISION',action_selected=action)
            if action['note']:state['hypotheses'].append({'claim':action['note'],'status':'UNVERIFIED'})
            if action['stop']:
                completed=len(state['progress']['completed']);unresolved=len(state['progress']['unresolved'])
                if completed<len(task.invoice_ids):stop('PARTIALLY_COMPLETED' if completed else 'NEEDS_MORE_EVIDENCE','MODEL_STOP_INCOMPLETE')
                elif unresolved:stop('PARTIALLY_COMPLETED' if unresolved<completed else 'NEEDS_MORE_EVIDENCE','EVIDENCE_INCOMPLETE')
                else:stop('COMPLETED_PENDING_REVIEW','INVESTIGATION_COMPLETE')
                break
            name,args=action['tool'],action['args']
            if not name or not args:stop('FAILED','INVALID_MODEL_ACTION');break
            if metrics['tool_calls']>=budget.max_tools or budget.tools_per_round<1:stop('BUDGET_EXHAUSTED','TOOL_LIMIT');break
            remaining=budget.total_seconds-(time.perf_counter()-started)
            inject=None
            if fault and not used_fault and name==fault['tool']:
                inject=fault['type'];used_fault=True;event('FAULT_INJECTION',type=inject,tool=name)
            telemetry.dispatch(model, telemetry.UNKNOWN)
            t=time.perf_counter();reply=worker.call(name,args,min(budget.tool_timeout_seconds,max(0,remaining)),inject)
            metrics['tool_calls']+=1;metrics['sql_queries']+=reply['queries']
            entry={'tool':name,'args':args,'output':reply['output'],'error':reply['error']}
            state['tool_history'].append(entry);event('TOOL',**entry,duration_ms=round((time.perf_counter()-t)*1000))
            telemetry.dispatch(model, True)
            fingerprint=json.dumps(entry,sort_keys=True,ensure_ascii=False);seen[fingerprint]=seen.get(fingerprint,0)+1
            if seen[fingerprint]>1:metrics['repeated_calls']+=1
            if reply['error']:
                metrics['tool_errors']+=1;key=(name,json.dumps(args,sort_keys=True));errors[key]=errors.get(key,0)+1
                if enhanced and recovery and reply['error'] in ['TIMEOUT','TRANSIENT'] and errors[key]<=budget.retries:
                    metrics['recoveries']+=1;event('RETRY_SCHEDULED',tool=name,reason=reply['error'],attempt=errors[key]);continue
                if reply['error'] not in ['TIMEOUT','TRANSIENT'] or not enhanced or not recovery:stop('FAILED',reply['error']);break
                if errors[key]>budget.retries:stop('FAILED','RETRY_EXHAUSTED');break
            else:
                i=args['invoice_id'];out=reply['output'];observed.setdefault(i,set()).add(name)
                state['completed_steps'].append({'tool':name,'invoice_id':i});state['evidence_refs']=sorted(set(state['evidence_refs']+out['evidence_refs']))
                if name=='calculate_payment_balance' and isinstance(out['data'],dict) and 'balance' in out['data']:
                    balances[i]=out['data'];state['confirmed_facts']=list(balances.values())
                    state['pending_questions']=[{'invoice_id':f['invoice_id'],'question':q} for f in balances.values() for q in f['unknowns']]
                if out['data']==[]:event('EMPTY_OBSERVATION',tool=name,invoice_id=i)
                if isinstance(out['data'],dict) and out['data'].get('conflict'):stop('NEEDS_MORE_EVIDENCE','EVIDENCE_CONFLICT');break
                if enhanced:
                    additions=[]
                    if name=='get_invoice' and not out['data'].get('supplier_id'):additions=['search_supplier_aliases']
                    if name=='calculate_payment_balance':
                        if out['data'].get('payment_status')=='PENDING' or out['data'].get('duplicate_candidates'):additions+=['search_bank_transactions']
                        if out['data'].get('paid') not in [None,'0.00']:additions+=['get_refund_records']
                    additions=[a for a in additions if a not in state['plan'][i]]
                    if additions:
                        before=deepcopy(state['plan']);state['plan'][i]+=additions;metrics['plan_revisions']+=1
                        change={'before':before,'observation':deepcopy(entry),'reason':'工具观察揭示主体或付款需要补充核查','after':deepcopy(state['plan']),'evidence_refs':out['evidence_refs'],'time':now(),'progress':deepcopy(state['progress'])}
                        state['plan_history'].append(change);event('PLAN_REVISED',**change)
                refresh_progress(i)
            if enhanced and seen[fingerprint]>budget.no_progress_limit:stop('FAILED','NO_PROGRESS');break
            event('PROGRESS',progress=deepcopy(state['progress']))
    except Exception as e:
        stop('FAILED','HARNESS_'+type(e).__name__);event('ERROR',error=type(e).__name__)
    finally:
        worker.close()
        telemetry.finish_pending(model)
    for f in state['confirmed_facts']:
        if f['invoice_id'] in state['progress']['completed']:
            state['proposals'].append({'id':state['run_id']+':'+f['invoice_id'],'invoice_id':f['invoice_id'],'status':'PENDING_REVIEW','evidence_refs':f['evidence_refs'],'kind':'REVIEW_RECOMMENDATION'})
    state['metrics']=metrics;metrics['elapsed_ms']=round((time.perf_counter()-started)*1000,3)
    event('STOP',reason=state['termination_reason'],status=state['execution_status'])
    return state
