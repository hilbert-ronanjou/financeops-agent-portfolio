"""Local scheduling seam after native validation and before tool dispatch."""
from copy import deepcopy
from time import perf_counter_ns

from backend.agent import protocol_telemetry as telemetry
from backend.agent.controlled_provider import ProviderFailure
from backend.agent.phase2_context import estimated_tokens
from experiments.eval_driven_optimization_02 import runtime

from .scheduler import Policy, Scheduler


class ScheduledModel(runtime.Model):
    def __init__(self,*args,policy=Policy(),**kwargs):
        super().__init__(*args,**kwargs)
        self.scheduler = Scheduler(self.unit.scope,runtime.BUILTIN.no_progress_limit,policy)
        self.history = []
        self.accepted_seen = 0
        self.input_proxy = 0
        self.output_proxy = 0
        self.events = []

    def messages(self,context):
        budget = runtime.BUILTIN
        count = estimated_tokens(context)
        if count > budget.input_tokens_per_request or self.input_proxy+count > budget.input_tokens_total:
            raise PermissionError('CONTEXT_LIMIT')
        self.input_proxy += count
        return super().messages(context)

    def emit(self,kind,**data):
        stamp = perf_counter_ns()
        details = {'decision':kind, 'state':self.scheduler.snapshot(), **data}
        self.events.append(details)
        self.unit.trace.record('deterministic_scheduler',self.unit.span_id,self.unit.role,
                               self.unit.invoices,stamp,perf_counter_ns(),details)

    def next_action(self,context):
        observed = context['history']
        switched = self.scheduler.update(observed)
        if switched or not self.events:
            self.emit('CURRENT_TASK_CHANGED' if switched else 'TASK_QUEUE_INITIALIZED')
        self.history.extend(deepcopy(observed[self.accepted_seen:]))
        self.accepted_seen = len(observed)
        while True:
            augmented = {**context,'history':self.history}
            if self.scheduler.policy.program_switch:
                augmented['task_schedule'] = self.scheduler.snapshot()
            action = super().next_action(augmented)
            cost = estimated_tokens(action)
            budget = runtime.BUILTIN
            if cost > budget.output_tokens_per_request or self.output_proxy+cost > budget.output_tokens_total:
                telemetry.dispatch(self,False)
                self.last_error = 'OUTPUT_LIMIT'
                raise ProviderFailure(self.last_error)
            self.output_proxy += cost
            if action.get('stop'):
                return action  # Existing Completion Gate and Finalization still decide.
            tool,args = action['tool'],action['args']
            decision,edges = self.scheduler.authorize(tool,args['invoice_id'])
            self.emit(decision,request_sequence=self.sequence,tool=tool,arguments=deepcopy(args),
                      original_tool_call=deepcopy(self.previous_call),relation_evidence=deepcopy(edges))
            if decision != 'SCHEDULER_LOCAL_SCOPE':
                return action
            telemetry.dispatch(self,False)
            telemetry.finish_pending(self)
            # NativeToolModel pairs this denial with the actual assistant tool call.
            # The business Harness sees only real worker observations.
            self.history.append({'tool':tool,'args':deepcopy(args),'output':None,'error':decision})
            if self.scheduler.stopped():
                self.last_error = 'SCHEDULER_NO_PROGRESS'
                self.emit(self.last_error,request_sequence=self.sequence)
                raise ProviderFailure(self.last_error)
