import uuid
import time
from backend.data.models import Run, Proposal, source_hash, now
from backend.agent.tools import Toolbox

def execute(db,task,request_key):
    old=db.query(Run).filter_by(request_key=request_key).first()
    if old:
        if old.task_id!=task.id or old.mode!='offline': raise ValueError('幂等键已用于其他任务或模式')
        return old
    started=time.perf_counter()
    context={'task_goal':task.goal,'confirmed_facts':[],'hypotheses':[],'evidence_refs':[],'completed_steps':[],'pending_questions':[],'proposed_actions':[],'execution_status':'RUNNING'}
    run=Run(id=str(uuid.uuid4()),task_id=task.id,request_key=request_key,mode='offline',status='RUNNING',context=context,trace=[],result={},source_hash=source_hash(db))
    db.add(run); db.flush()
    tools=Toolbox(db,task); trace=[]; results=[]
    def event(action,tool=None,args=None,result=None,error=None,ms=0,refs=None):
        trace.append({'step':len(trace)+1,'time':now(),'action':action,'tool':tool,'args':args,'result':result,'duration_ms':ms,'error':error,'evidence_refs':refs or []})
    def call(tool,i):
        t=time.perf_counter()
        try:
            out=tools.call(tool,{'invoice_id':i})
            event('TOOL',tool,{'invoice_id':i},out['data'],ms=round((time.perf_counter()-t)*1000),refs=out['evidence_refs'])
            context['evidence_refs']=sorted(set(context['evidence_refs']+out['evidence_refs']))
            context['completed_steps'].append({'tool':tool,'invoice_id':i})
            return out['data']
        except Exception as e:
            event('TOOL',tool,{'invoice_id':i},error=str(e),ms=round((time.perf_counter()-t)*1000)); raise
    try:
        event('PLAN',result={'goal':task.goal,'strategy':'逐张读取单据；依据缺失字段、核对差异和付款状态决定补充查询。'})
        for i in task.invoice_ids:
            inv=call('get_invoice',i)
            call('get_purchase_order',i); call('get_receipts',i)
            if not inv.get('supplier_id'):
                event('REPLAN',result={'reason':'发票主体字段缺失，查询有证据的历史名称'})
                call('search_supplier_aliases',i)
            call('get_payment_records',i)
            match=call('run_three_way_match',i)
            if match['paid']!='0.00': call('get_refund_records',i)
            balance=call('calculate_payment_balance',i)
            if balance['payment_status']=='PENDING' or balance['duplicate_candidates']:
                event('REPLAN',result={'reason':'付款归属或重复候选未解决，查询银行流水；相同金额不能直接确认重复'})
                call('search_bank_transactions',i)
                context['hypotheses'].append({'invoice_id':i,'claim':'付款可能需要重新归属或重复调查，尚未确认','status':'UNVERIFIED'})
            call('get_evidence',i)
            results.append(balance)
            context['confirmed_facts'].append(balance)
            for q in balance['unknowns']: context['pending_questions'].append({'invoice_id':i,'question':q})
            suggestion={'invoice_id':i,'recommendation':'补充单据或付款归属证据' if balance['unknowns'] else '人工核查异常' if balance['issues'] else '核对完成，请人工审核','status':'PENDING_REVIEW','evidence_refs':balance['evidence_refs']}
            prop=Proposal(id=str(uuid.uuid4()),run_id=run.id,invoice_id=i,kind='REVIEW_RECOMMENDATION',data=suggestion)
            db.add(prop); context['proposed_actions'].append({'proposal_id':prop.id,**suggestion})
            event('SUBMIT_REVIEW',result=suggestion,refs=balance['evidence_refs'])
            if 'UNALLOCATED_PAYMENT' in balance['unknowns']:
                link={'invoice_id':i,'candidate_payment_ids':[p['id'] for p in call('get_payment_records',i) if p.get('invoice_hint')==i],'status':'UNCONFIRMED','reason':'仅为调查候选，需独立证据与人工确认'}
                db.add(Proposal(id=str(uuid.uuid4()),run_id=run.id,invoice_id=i,kind='PAYMENT_LINK_CANDIDATE',data=link))
        run.status='NEEDS_MORE_EVIDENCE' if context['pending_questions'] else 'COMPLETED_PENDING_REVIEW'
        context['execution_status']=run.status
        event('STOP',result={'reason':run.status})
    except Exception as e:
        run.status='FAILED'; context['execution_status']='FAILED'; event('STOP',error=str(e),result={'reason':'TOOL_ERROR'})
    run.context=context; run.trace=trace; run.result={'invoices':results}; run.duration_ms=round((time.perf_counter()-started)*1000)
    db.flush()
    return run
