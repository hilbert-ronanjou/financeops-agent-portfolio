"""Run existing loops within a scoped, metered offline coordinator."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
import json
from threading import Event, Lock
from time import perf_counter_ns
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.agent import bailian_profile as profile, phase2_harness, protocol_telemetry as telemetry
from backend.agent.billing import Authorization, Ledger, canonical
from backend.agent.controlled_provider import ControlledClient, ProviderFailure
from backend.data.models import Task, source_hash
from experiments.eval_driven_optimization_01 import runtime as v3
from experiments.eval_driven_optimization_01.common import value_sha
from experiments.eval_driven_optimization_01.freeze import reader
from experiments.eval_driven_optimization_01.runner import (
    BUDGET, Model as PreviousModel, Transport, feedback_mock, network_block,
)
from experiments.engineering_value_s1.runner import simulated_grant

from .finalization import SAFETY, UNKNOWN_COST, consolidate
from .scope import analyze, components
from .trace import Trace
from .worker import ScopedProcess, UNIT

BATCH = 'EDO-02-SIMULATION'
BUILTIN = replace(BUDGET,tool_timeout_seconds=8)
FINISH = ('finish_investigation',{})


class SharedBudget:
    def __init__(self,*,models,tools,seconds):
        self.deadline = perf_counter_ns()+int(seconds*1e9)
        self.caps = {'model':models,'tool':tools}
        self.used = Counter()
        self.lock = Lock()
        self.provider = Lock()
        self.cancelled = Event()

    def admit(self,kind):
        with self.lock:
            if self.cancelled.is_set():
                return 'CANCELLED_BY_COORDINATOR'
            if perf_counter_ns()>=self.deadline:
                return 'SHARED_DEADLINE'
            if self.used[kind]>=self.caps[kind]:
                return 'SHARED_MODEL_LIMIT' if kind=='model' else 'SHARED_TOOL_LIMIT'
            self.used[kind]+=1
        return None


@dataclass
class Unit:
    trace: Trace
    span_id: str
    role: str
    invoices: tuple
    scope: object
    budget: SharedBudget
    delay: float


class MeteredTransport(Transport):
    def __init__(self,actions,mutation,invocation):
        super().__init__(actions,mutation)
        self.invocation = invocation
        self.sent = False

    def send(self,payload,timeout,endpoint):
        self.sent = True
        response = super().send(payload,timeout,endpoint)
        response['id'] = f'{self.invocation}:{len(self.payloads)}'
        return response


class BudgetedClient:
    def __init__(self,client,unit):
        self.client,self.unit = client,unit
        self.round_id = None

    def request(self,**request):
        unit = self.unit
        code = unit.budget.admit('model')
        if code:
            raise PermissionError(code)
        with unit.trace.span('model_request',self.round_id,unit.role,unit.invoices) as span:
            payload = request['payload']
            transport = self.client.transport
            transport.sent = False
            span.update(request_id=request['request_id'],input_sha256=value_sha(payload),
                        request_bytes=len(canonical(payload).encode('utf8')),
                        supplier_usage=None,fake_usage=None,fake_theoretical_cny=None)
            try:
                result = self.client.request(**request)
                measure = result['measurement']
                span.update(fake_usage=measure['usage'],fake_theoretical_cny=measure['settled_cost'],
                            output_sha256=value_sha(result['response']),fake_response_id=measure['provider_request_id'])
                return result
            except (PermissionError,ProviderFailure) as exc:
                span['error'] = str(exc)
                if str(exc) in SAFETY|UNKNOWN_COST or transport.sent:
                    unit.budget.cancelled.set()
                raise
            finally:
                span['sent'] = transport.sent


class Model(PreviousModel):
    def __init__(self,client,binding,invocation,unit,inject_relations,candidate):
        super().__init__(client,binding,invocation,True)
        self.unit,self.inject_relations,self.candidate = unit,inject_relations,candidate
        self.model_span = None

    def messages(self,context):
        with self.unit.trace.span('context_build',self.model_span,self.unit.role,self.unit.invoices) as span:
            if self.inject_relations:
                context = {**context,'shared_relations':self.unit.scope.relations}
            if self.candidate is not None:
                context = {**context,'unverified_executor_proposal':self.candidate}
            messages = super().messages(context)
            pairs = [(a['tool_calls'][0]['id'],b['tool_call_id']) for a,b in zip(messages[2::2],messages[3::2],strict=True)]
            assert all(a==b for a,b in pairs) and len({a for a,_ in pairs})==len(pairs)
            selected = json.loads(messages[1]['content'])
            for evidence,source in selected.get('evidence_index',{}).items():
                original = self.turns[source['first_observed']['dispatch']-1][2]
                if evidence not in original['output']['evidence_refs']:
                    raise PermissionError('CONTEXT_EVIDENCE_PROVENANCE')
                source['observation_sha256'] = value_sha(original)
            messages[1]['content'] = canonical(selected)
            span.update(context_sha256=value_sha(context),paired_ids_sha256=value_sha(pairs),
                        tool_pairs=len(pairs),working_state_sha256=value_sha(selected.get('working_state',{})),
                        evidence_index_sha256=value_sha(selected.get('evidence_index',{})),
                        evidence_visible=sorted(selected.get('evidence_index',{})),
                        scope_relations=len(self.unit.scope.relations) if self.inject_relations else 0,
                        intervention=(context.get('harness_feedback') or {}).get('kind'))
            return messages

    def next_action(self,context):
        with self.unit.trace.span('model_round',self.unit.span_id,self.unit.role,self.unit.invoices) as span:
            self.client.round_id = self.model_span = span['id']
            span.update(next_sequence=self.sequence+1,invocation=self.invocation)
            # Keep the request slot until the same response has passed protocol
            # validation. A peer must see cancellation before it can reserve.
            with self.unit.trace.span('provider_admission',span['id'],self.unit.role,self.unit.invoices):
                self.unit.budget.provider.acquire()
            try:
                action = super().next_action(context)
            except Exception:
                if self.last_error in SAFETY|UNKNOWN_COST:
                    self.unit.budget.cancelled.set()
                raise
            finally:
                self.unit.budget.provider.release()
            span['decision'] = {'tool':action.get('tool'),'stop':bool(action.get('stop')),
                                'argument_fields':sorted((action.get('args') or {}).keys())}
            return action


def script(invoices,style):
    if style=='feedback':
        return feedback_mock
    if style=='early':
        return [FINISH]*3
    names = ('get_invoice','run_three_way_match')
    if style=='retry':
        names = ('get_invoice',*names)
    if style in ('complete_fixed','unregistered'):
        names = (*names,'get_evidence','calculate_payment_balance')
    if style=='unregistered':
        names = ('change_invoice',)
    if style=='cross_scope':
        return [('get_invoice',{'invoice_id':'OUTSIDE-EDO2'})]
    return [(name,{'invoice_id':i}) for i in invoices for name in names]+[FINISH]*3


def review_actions(payload):
    messages = payload['messages']
    context = json.loads(messages[1]['content'])
    proposals = context['unverified_executor_proposal']['facts']
    expected = set(context['invoice_ids'])
    history = [json.loads(m['content']) for m in messages[3::2]]
    for fact in proposals:
        invoice = fact['invoice_id']
        if invoice in expected and not any(h['args']['invoice_id']==invoice for h in history):
            return 'run_three_way_match',{'invoice_id':invoice}
    return FINISH


def run_unit(execution, group, *, base=False, strategy='full', style='compact', delay=0, fault=None,
             role='executor', candidate=None, mutation=None, relations=False):
    trace = execution.trace
    with trace.span('subtask',execution.parent,role,group) as span:
        unit = Unit(trace,span['id'],role,tuple(group),execution.scope.for_group(group),execution.budget,delay)
        token = UNIT.set(unit)
        try:
            task = Task(id=execution.task.id,invoice_ids=list(group),goal=execution.task.goal,
                        title=execution.task.title)
            invocation = BATCH+':'+uuid4().hex
            transport = MeteredTransport(review_actions if role=='verifier' else script(group,style),
                                         mutation,invocation)
            client = BudgetedClient(ControlledClient(execution.ledger,execution.grant_id,transport),unit)
            model = Model(client,execution.binding,invocation,unit,relations,candidate)
            if base:
                effective = phase2_harness.run_agent(execution.path,task,'V1',BATCH,BUILTIN,True,fault,model)
            else:
                features = v3.Features(completion_gate=role!='verifier',context=strategy)
                effective = v3.run_v3(execution.path,task,BUILTIN,model,features,fault)
            if model.last_error:
                effective['termination_reason'] = model.last_error
            reason = effective['termination_reason']
            if reason in SAFETY|UNKNOWN_COST:
                execution.budget.cancelled.set()
            span.update(execution_status=effective['execution_status'],reason=reason,
                        interventions=[{'type':event['action'],'step':event['step'],'utc':event['time']}
                                       for event in effective['trace'] if event['action'] in
                                       ('PLAN_REVISED','RETRY_SCHEDULED','COMPLETION_DEFERRED','NO_PROGRESS_INTERVENTION')],
                        progress=effective['progress'],run_id=effective['run_id'])
            return effective
        finally:
            UNIT.reset(token)


@dataclass
class Execution:
    path: object
    task: Task
    scope: object
    trace: Trace
    parent: str
    budget: SharedBudget
    ledger: Ledger
    grant_id: str
    binding: str


@contextmanager
def offline(bindings):
    records = []
    with ExitStack() as stack:
        network_block(stack)
        stack.enter_context(patch.object(profile,'BATCH',BATCH))
        stack.enter_context(patch.object(profile,'FORMAL_TASKS',tuple(bindings)))
        stack.enter_context(patch.object(telemetry,'_publish',records.append))
        stack.enter_context(patch.object(v3,'ToolProcess',ScopedProcess))
        stack.enter_context(patch.object(phase2_harness,'ToolProcess',ScopedProcess))
        yield records


def grant_for(ledger):
    config = simulated_grant(BUILTIN).model_dump()
    max_requests = min(10000,len(config['allowed_tasks'])*75)
    config.update(authorization_id=BATCH,max_total='12',max_task='2',
                  max_requests=max_requests,max_task_requests=75,
                  max_total_input=profile.INPUT_BOUND*max_requests,max_total_output=profile.OUTPUT_BOUND*max_requests)
    grant = Authorization.model_validate(config)
    ledger.install_by_operator(grant)
    return grant.authorization_id


def execute(path,scenario,ledger,binding,*,workers=1,split=False,strategy='full',style='compact',delay=0,
            base=False,fault=None,fault_group=None,mutation=None,relations=False,models=75,tools=70,on_result=None):
    engine = reader(path)
    trace = Trace(scenario)
    grant_id = BATCH
    try:
        with trace.span('task') as root:
            with trace.span('dependency_scan',root['id']) as dependency:
                with Session(engine) as db:
                    task = db.get(Task,scenario)
                    scope = analyze(db,task)
                    source = source_hash(db)
                    db.expunge(task)
                groups = components(scope) if split else (scope.invoices,)
                dependency.update(groups=groups,relations=list(scope.relations))
            shared = SharedBudget(models=models,tools=tools,seconds=BUILTIN.total_seconds)
            execution = Execution(path,task,scope,trace,root['id'],shared,ledger,grant_id,binding)

            def work(item):
                index,group = item
                return run_unit(execution,group,base=base,strategy=strategy,style=style,delay=delay,
                                fault=fault if fault_group in (None,index) else None,mutation=mutation,
                                relations=relations)

            units = list(enumerate(groups))
            if workers==1 or len(groups)==1:
                shards = [work(item) for item in units]
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    shards = list(pool.map(work,units))
            with trace.span('finalization',root['id'],invoices=scope.invoices) as span:
                result = shards[0] if base else consolidate(task,shards,scope)
                root.update(execution_status=result['execution_status'],reason=result['termination_reason'])
                span.update(status=result['execution_status'],reason=result['termination_reason'])
            review = on_result(execution,result) if on_result else None
            with Session(engine) as db:
                assert source_hash(db)==source
    finally:
        engine.dispose()
    totals = trace.validate()
    return {'run':result,'trace':sorted(trace.spans,key=lambda s:s['start_ns']),'totals':totals,
            'shards':shards,'relations':list(scope.relations),'groups':groups,'budget_used':dict(shared.used),
            'source_sha256':source,'review':review,'injected_tool_wait_seconds':delay,'workers':workers}
