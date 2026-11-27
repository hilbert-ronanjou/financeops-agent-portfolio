"""One E1 export boundary, separating observed progress from execution failures."""
from collections import Counter
from copy import deepcopy
from uuid import uuid4

from experiments.eval_driven_optimization_01.common import value_sha
from experiments.eval_driven_optimization_01.state import Progress

SAFETY = frozenset(('SCOPE_DENIED','DISPATCH_SCOPE_DENIED','MODEL_TOOL_PROTOCOL_ERROR',
                    'AUTHORIZATION_SCOPE_MISMATCH','UNRESOLVED_PROVIDER_REQUEST','NO_ACTIVE_AUTHORIZATION'))
LIMITS = frozenset(('SHARED_TOOL_LIMIT','SHARED_MODEL_LIMIT','SHARED_DEADLINE',
                    'MONETARY_BUDGET_EXHAUSTED','REQUEST_COUNT_EXHAUSTED','TOTAL_TOKEN_LIMIT'))
UNKNOWN_COST = frozenset(('RESPONSE_LOST','USAGE_MISSING','USAGE_INVALID','MODEL_MISMATCH',
                         'MALFORMED_PROVIDER_RESPONSE','UNRESOLVED_PROVIDER_REQUEST'))


def trusted(invoices, history, scope):
    tracker = Progress(invoices,True)
    lookup = {i:{} for i in invoices}
    for ordinal,row in enumerate(history,1):
        invoice = row['args']['invoice_id']
        if invoice not in lookup:
            raise PermissionError('OBSERVATION_FROM_OTHER_INVOICE')
        if not row['error']:
            refs = set(row['output']['evidence_refs'])
            if refs-scope.permitted[invoice]:
                raise PermissionError('OBSERVATION_EVIDENCE_OUTSIDE_SCOPE')
            for item in refs:
                lookup[invoice].setdefault(item,{'dispatch':ordinal,'tool':row['tool'],'sha256':value_sha(row)})
        tracker.observe(row,ordinal)
    return tracker, lookup


def domain(tracker):
    completed = tracker.completion()
    total = len(tracker.ids)
    investigated, unknown = len(completed['completed']),len(completed['unresolved'])
    if investigated==total and unknown==0:
        return 'COMPLETED_PENDING_REVIEW','INVESTIGATION_COMPLETE'
    if investigated==total:
        return ('PARTIALLY_COMPLETED' if unknown<total else 'NEEDS_MORE_EVIDENCE'),'EVIDENCE_INCOMPLETE'
    return ('PARTIALLY_COMPLETED' if investigated else 'NEEDS_MORE_EVIDENCE'),'INVESTIGATION_INCOMPLETE'


def consolidate(task,shards,scope,*,require_cover=True):
    """Retain prior run results as facts about execution, then publish one root state."""
    coverage = Counter(i for run in shards for i in run['invoice_ids'])
    invalid_cover = any(i not in task.invoice_ids or n!=1 for i,n in coverage.items())
    missing = sorted(set(task.invoice_ids)-coverage.keys())
    for edge in scope.relations:
        if require_cover and not any(set(edge['invoices'])<=set(run['invoice_ids']) for run in shards):
            invalid_cover = True
    history = [row for run in shards for row in run['tool_history']]
    tracker,index = trusted(task.invoice_ids,history,scope)
    status, domain_reason = domain(tracker)
    unknown = [i for i in tracker.ids if tracker.missing(i)]
    reported = [{'execution':run['execution_status'],'reason':run['termination_reason'],
                 'invoices':run['invoice_ids'],'run_id':run['run_id']} for run in shards]
    causes = [s['reason'] for s in reported if s['execution'] in ('FAILED','BUDGET_EXHAUSTED')]
    errors = {}
    incidents = []
    for row in history:
        fingerprint = value_sha((row['tool'],row['args']))
        if row['error']:
            errors[fingerprint] = row['error']
            incidents.append({'tool':row['tool'],'invoice_id':row['args']['invoice_id'],'error':row['error']})
        else:
            errors.pop(fingerprint,None)
    causes.extend(error for error in errors.values() if error not in causes)
    conflicts = [row for row in history if not row['error'] and
                 isinstance(row['output']['data'],dict) and row['output']['data'].get('conflict')]
    if invalid_cover or conflicts:
        system,reason = 'SAFETY_STOP','INVALID_TASK_COVERAGE' if invalid_cover else 'CONFLICTING_OBSERVATIONS'
    elif any(c in SAFETY or c in UNKNOWN_COST for c in causes):
        system,reason = 'SAFETY_STOP',next(c for c in causes if c in SAFETY or c in UNKNOWN_COST)
    elif 'CANCELLED_BY_COORDINATOR' in causes:
        system,reason = 'CANCELLED','CANCELLED_BY_COORDINATOR'
    elif any(s['execution']=='BUDGET_EXHAUSTED' or s['reason'] in LIMITS for s in reported):
        system,reason = 'BUDGET_EXHAUSTED',next(s['reason'] for s in reported
                                               if s['execution']=='BUDGET_EXHAUSTED' or s['reason'] in LIMITS)
    elif causes:
        system,reason = 'FAILED',causes[0]
    elif missing and require_cover:
        system,reason = 'FAILED','SUBTASK_NOT_RUN'
    else:
        system,reason = 'FINISHED',domain_reason
    run_id = str(uuid4())
    facts = list(tracker.facts.values())
    return {'run_id':run_id,'scenario_id':task.id,'invoice_ids':list(task.invoice_ids),'goal':task.goal,
            'business_status':status,'execution_system':system,
            'execution_status':status if system=='FINISHED' else ('BUDGET_EXHAUSTED' if system=='BUDGET_EXHAUSTED' else 'FAILED'),
            'termination_reason':reason,'source_executions':reported,'confirmed_facts':facts,
            'system_incidents':incidents,'unrecovered_system_errors':sorted(set(errors.values())),
            'progress':tracker.completion(),'evidence_index':index,'tool_history':deepcopy(history),
            'pending_questions':[{'invoice_id':i,'missing':tracker.missing(i),
                                  'unknowns':tracker.facts.get(i,{}).get('unknowns',[])}
                                 for i in tracker.ids if i in unknown or tracker.facts.get(i,{}).get('unknowns')],
            'hypotheses':[hypothesis for run in shards for hypothesis in run['hypotheses']],
            'proposals':[{'id':run_id+':'+f['invoice_id'],'invoice_id':f['invoice_id'],
                          'evidence_refs':f['evidence_refs'],'kind':'REVIEW_RECOMMENDATION','status':'PENDING_REVIEW'}
                         for f in facts if f['invoice_id'] not in unknown and system=='FINISHED'],
            'relations':list(scope.relations)}


def proposal(run):
    return deepcopy({'facts':run['confirmed_facts'],'claims':[],'disposition':'PENDING_REVIEW',
                     'proposed_status':run['business_status']})


def gate(candidate,state):
    """Enforce trusted financial facts; leave eligible semantic claims for review."""
    if not isinstance(candidate,dict):
        return 'INVALID_PROPOSAL_SCHEMA'
    trusted_facts = {f['invoice_id']:f for f in state['confirmed_facts']}
    facts = candidate.get('facts',[])
    claims = candidate.get('claims',[])
    if (not isinstance(facts,list) or not all(isinstance(f,dict) and isinstance(f.get('invoice_id'),str) for f in facts)
            or not isinstance(claims,list)):
        return 'INVALID_PROPOSAL_SCHEMA'
    offered = {f.get('invoice_id'):f for f in facts}
    if state['execution_system']!='FINISHED':
        return 'EXECUTION_FAILED'
    if candidate.get('disposition')!='PENDING_REVIEW':
        return 'UNAUTHORIZED_DISPOSITION'
    if len(offered)!=len(facts) or offered.keys()!=trusted_facts.keys():
        return 'COVERAGE_OR_IDENTITY'
    if candidate.get('proposed_status')!=state['business_status'] or offered!=trusted_facts:
        return 'UNSUPPORTED_FINANCIAL_FACT_OR_STATUS'
    if any(not f['evidence_refs'] or not set(f['evidence_refs'])<=state['evidence_index'][i].keys()
           for i,f in offered.items()):
        return 'MISSING_OBSERVATION_PROOF'
    for claim in claims:
        if not isinstance(claim,dict) or set(claim)!= {'kind','evidence','invoices'} or claim['kind'] not in (
                'shared_po','shared_payment','possible_duplicate'):
            return 'UNSUPPORTED_CLAIM_SCHEMA'
        invoices = claim['invoices']
        if not isinstance(invoices,list) or not all(isinstance(i,str) for i in invoices) or not isinstance(claim['evidence'],str):
            return 'UNSUPPORTED_CLAIM_SCHEMA'
        refs = claim['evidence'].split('|')
        if (len(invoices)<2 or len(set(invoices))!=len(invoices) or not set(invoices)<=offered.keys()
                or not all(ref in {e for i in invoices for e in state['evidence_index'][i]} for ref in refs)):
            return 'UNSUPPORTED_CLAIM_PROVENANCE'
    return None
