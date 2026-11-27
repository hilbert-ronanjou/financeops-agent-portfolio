"""Opt-in tool-calling model loop. No network calls unless explicitly selected.

Model text is an unverified hypothesis. Persisted financial facts only come from
validated server-side tool results, never from model self-reports.
"""
import json
import time
import uuid
from backend.data.models import Run,Proposal,source_hash,now
from backend.agent.tools import Toolbox

TOOLS=['get_invoice','get_purchase_order','get_receipts','get_payment_records','get_refund_records','search_bank_transactions','search_supplier_aliases','run_three_way_match','calculate_payment_balance','get_evidence']

def execute_model(db,task,request_key,model,max_turns=40):
    previous=db.query(Run).filter_by(request_key=request_key).first()
    if previous:
        if previous.task_id!=task.id or previous.mode!='llm': raise ValueError('幂等键属于其他任务或模式')
        return previous
    started=time.perf_counter(); trace=[]; toolbox=Toolbox(db,task)
    context={'task_goal':task.goal,'confirmed_facts':[],'hypotheses':[],'evidence_refs':[],'completed_steps':[],'pending_questions':[],'proposed_actions':[],'execution_status':'RUNNING'}
    run=Run(id=str(uuid.uuid4()),task_id=task.id,request_key=request_key,mode='llm',status='RUNNING',context=context,trace=[],result={},source_hash=source_hash(db));db.add(run);db.flush()
    verified={}; observed={}; messages=[{'role':'system','content':'你是模拟财务调查员。只使用给定工具查询任务范围内单据。每张发票必须获取发票、三单与付款计算及证据。证据不足保留未知，不确认付款关联，不审批。完成时停止调用工具；你的文字仅视为未验证假设。'}, {'role':'user','content':json.dumps({'goal':task.goal,'invoice_ids':task.invoice_ids},ensure_ascii=False)}]
    schemas=[{'type':'function','function':{'name':name,'description':'读取模拟单据或进行确定性核对；invoice_id 必须在当前任务范围内。','parameters':{'type':'object','properties':{'invoice_id':{'type':'string'}},'required':['invoice_id'],'additionalProperties':False}}} for name in TOOLS]
    def event(action,tool=None,args=None,result=None,error=None,ms=0,refs=None):
        trace.append({'step':len(trace)+1,'time':now(),'action':action,'tool':tool,'args':args,'result':result,'duration_ms':ms,'error':error,'evidence_refs':refs or []})
    event('PLAN',result={'strategy':'配置模型根据真实工具返回选择下一步；最多 '+str(max_turns)+' 轮'})
    try:
        for turn in range(max_turns):
            start=time.perf_counter()
            reply=model.next_action(messages,schemas)
            message=reply['choices'][0]['message']
            # Only public response fields are retained; no credentials or hidden reasoning.
            message={k:v for k,v in message.items() if k in ['role','content','tool_calls']}
            message['role']='assistant'; calls=message.get('tool_calls') or []
            if len(calls)>50: raise ValueError('模型单轮工具数量超出上限')
            event('MODEL_DECISION',result={'tool_calls':calls,'content':message.get('content')},ms=round((time.perf_counter()-start)*1000))
            messages.append(message)
            if message.get('content'): context['hypotheses'].append({'claim':message['content'],'status':'UNVERIFIED'})
            if not calls: break
            for c in calls:
                name=c['function']['name']; args=json.loads(c['function']['arguments']); start=time.perf_counter()
                try:
                    out=toolbox.call(name,args)
                    event('TOOL',name,args,out['data'],ms=round((time.perf_counter()-start)*1000),refs=out['evidence_refs'])
                    i=args['invoice_id']; observed.setdefault(i,set()).add(name)
                    if name=='calculate_payment_balance': verified[i]=out['data']
                    context['evidence_refs']=sorted(set(context['evidence_refs']+out['evidence_refs']))
                    context['completed_steps'].append({'tool':name,'invoice_id':i})
                    messages.append({'role':'tool','tool_call_id':c['id'],'content':json.dumps(out,ensure_ascii=False)})
                except Exception as e:
                    event('TOOL',name,args,error=type(e).__name__); raise
        else:
            context['pending_questions'].append({'question':'MODEL_TURN_BUDGET_EXHAUSTED'})
        required={'get_invoice','run_three_way_match','calculate_payment_balance','get_evidence'}
        for i in task.invoice_ids:
            if i not in verified or not required.issubset(observed.get(i,set())):
                context['pending_questions'].append({'invoice_id':i,'question':'MODEL_INVESTIGATION_INCOMPLETE'});continue
            fact=verified[i];context['confirmed_facts'].append(fact)
            context['pending_questions'] += [{'invoice_id':i,'question':q} for q in fact['unknowns']]
            suggestion={'invoice_id':i,'status':'PENDING_REVIEW','recommendation':'请人工核查确定性结果与证据；模型文字尚未验证','evidence_refs':fact['evidence_refs']}
            p=Proposal(id=str(uuid.uuid4()),run_id=run.id,invoice_id=i,kind='REVIEW_RECOMMENDATION',data=suggestion);db.add(p)
            context['proposed_actions'].append({'proposal_id':p.id,**suggestion});event('SUBMIT_REVIEW',result=suggestion,refs=fact['evidence_refs'])
        run.status='NEEDS_MORE_EVIDENCE' if context['pending_questions'] else 'COMPLETED_PENDING_REVIEW'
    except Exception as e:
        # Avoid logging provider payloads, headers or keys on request errors.
        run.status='FAILED';event('ERROR',error=type(e).__name__)
    context['execution_status']=run.status;event('STOP',result={'reason':run.status})
    run.context=context;run.trace=trace;run.result={'invoices':context['confirmed_facts']};run.duration_ms=round((time.perf_counter()-started)*1000);db.flush();return run
