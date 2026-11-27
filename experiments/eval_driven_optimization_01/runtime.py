"""V3 policy loop around the existing isolated worker, Action and budget."""
from collections import Counter
from dataclasses import asdict
from time import perf_counter_ns
from uuid import uuid4

from backend.agent import protocol_telemetry as telemetry
from backend.agent.model_runtime import TOOLS
from backend.agent.phase2_context import estimated_tokens
from backend.agent.phase2_harness import Action, ToolProcess
from backend.agent.tools import ToolInput
from backend.data.models import now

from .common import value_sha
from .context import context_for
from .state import Features, Progress, Watchdog

RECOVERABLE_READ_ERRORS = frozenset(('TIMEOUT','TRANSIENT'))
GATE_MAX_CONTINUATIONS = 2


def classify(progress, invoice_ids, incomplete_reason):
    completed, unresolved = (len(progress[key]) for key in ('completed', 'unresolved'))
    if completed != len(invoice_ids):
        return ('PARTIALLY_COMPLETED' if completed else 'NEEDS_MORE_EVIDENCE', incomplete_reason)
    if unresolved:
        return ('PARTIALLY_COMPLETED' if unresolved < completed else 'NEEDS_MORE_EVIDENCE', 'EVIDENCE_INCOMPLETE')
    return 'COMPLETED_PENDING_REVIEW', 'INVESTIGATION_COMPLETE'


def run_v3(path, task, budget, model, features=Features(), fault=None):
    tracker = Progress(task.invoice_ids, features.state_progress)
    watchdog = Watchdog(budget.no_progress_limit)
    worker = ToolProcess(path, task.id)
    run = {
        'run_id': str(uuid4()), 'scenario_id': task.id, 'variant_id': 'V3', 'goal': task.goal,
        'invoice_ids': list(task.invoice_ids), 'plan': {i: task.goal for i in task.invoice_ids},
        'plan_history': [], 'confirmed_facts': [], 'pending_questions': [], 'hypotheses': [],
        'evidence_refs': [], 'tool_history': [], 'trace': [], 'contexts': [], 'proposals': [],
        'progress': tracker.completion(), 'working_state': tracker.snapshot(), 'provenance': tracker.provenance,
        'execution_status': 'RUNNING', 'termination_reason': None, 'budget': asdict(budget),
        'features': asdict(features), 'harness_feedback': None,
    }
    telemetry.bind_run(model, run['run_id'])
    counts, fingerprints, retries = Counter(), Counter(), Counter()
    started = perf_counter_ns()
    gate_attempts = 0
    used_fault = False

    def event(action, **details):
        run['trace'].append({'step':len(run['trace'])+1, 'time':now(), 'action':action, **details})

    def stop(status, reason):
        run.update(execution_status=status, termination_reason=reason)

    event('PLAN', policy='observation backed')
    try:
        while run['execution_status'] == 'RUNNING':
            remaining = budget.total_seconds - (perf_counter_ns()-started)/1e9
            if remaining <= 0:
                stop('BUDGET_EXHAUSTED','TOTAL_TIME')
                break
            if counts['rounds'] >= min(budget.max_rounds, budget.max_model_requests):
                stop('BUDGET_EXHAUSTED','ROUND_LIMIT')
                break
            selecting = perf_counter_ns()
            context = context_for(run, features.context)
            tokens = estimated_tokens(context)
            run['contexts'].append({'round':counts['rounds']+1,'strategy':features.context,
                                    'context_sha256':value_sha(context), 'tokens_estimated':tokens,
                                    'selection_ns':perf_counter_ns()-selecting})
            if tokens > budget.input_tokens_per_request or counts['input_tokens_estimated']+tokens > budget.input_tokens_total:
                stop('BUDGET_EXHAUSTED','CONTEXT_LIMIT')
                break
            counts['input_tokens_estimated'] += tokens
            counts['rounds'] += 1
            try:
                action = Action.model_validate(model.next_action(context)).model_dump()
            except Exception as exc:
                counts['model_errors'] += 1
                stop('FAILED', model.last_error or 'MODEL_FAILURE')
                event('ERROR', stage='model_or_protocol', error=type(exc).__name__)
                break
            out = estimated_tokens(action)
            counts['output_tokens_estimated'] += out
            if out > budget.output_tokens_per_request or counts['output_tokens_estimated'] > budget.output_tokens_total:
                stop('BUDGET_EXHAUSTED','OUTPUT_LIMIT')
                break
            event('DECISION', action_selected=action)
            run['harness_feedback'] = None
            if action['note']:
                run['hypotheses'].append({'claim':action['note'], 'status':'UNVERIFIED'})
            if action['stop']:
                pending = [i for i in task.invoice_ids if i not in run['progress']['completed']]
                if features.completion_gate and pending and gate_attempts < GATE_MAX_CONTINUATIONS:
                    gate_attempts += 1
                    run['harness_feedback'] = {'kind':'COMPLETE_OR_EXPLAIN', 'pending':{i:tracker.missing(i) for i in pending}}
                    event('COMPLETION_DEFERRED', attempt=gate_attempts, feedback=run['harness_feedback'])
                    continue
                stop(*classify(run['progress'], task.invoice_ids, 'MODEL_STOP_INCOMPLETE'))
                break
            name, args = action['tool'], action['args']
            checked = ToolInput.model_validate(args).model_dump()
            if name not in TOOLS or checked['invoice_id'] not in tracker.ids:
                stop('FAILED','DISPATCH_SCOPE_DENIED')
                break
            if counts['tool_calls'] >= budget.max_tools or budget.tools_per_round < 1:
                stop('BUDGET_EXHAUSTED','TOOL_LIMIT')
                break
            inject = fault['type'] if fault and not used_fault and name == fault['tool'] else None
            if inject:
                used_fault = True
                event('FAULT_INJECTION', type=inject, tool=name)
            invoice = checked['invoice_id']
            before_global, before_local = tracker.semantic(), tracker.semantic(invoice)
            telemetry.dispatch(model, telemetry.UNKNOWN)
            t0 = perf_counter_ns()
            remaining = budget.total_seconds-(t0-started)/1e9
            reply = worker.call(name, checked, min(budget.tool_timeout_seconds,max(0,remaining)), inject)
            elapsed = (perf_counter_ns()-t0)/1e6
            counts['tool_calls'] += 1
            counts['sql_queries'] += reply['queries']
            telemetry.dispatch(model, True)
            row = {'tool':name,'args':checked,'output':reply['output'],'error':reply['error']}
            run['tool_history'].append(row)
            event('TOOL', **row, duration_ms=elapsed)
            stamp = value_sha(row)
            fingerprints[stamp] += 1
            counts['repeated_calls'] += int(fingerprints[stamp]>1)
            tracker.observe(row, counts['tool_calls'])
            run['working_state'] = tracker.snapshot()
            if reply['error']:
                counts['tool_errors'] += 1
                key = (name, value_sha(checked))
                retries[key] += 1
                if (features.tool_reliability and reply['error'] in RECOVERABLE_READ_ERRORS
                        and retries[key] <= budget.retries):
                    counts['recoveries'] += 1
                    run['harness_feedback'] = {'kind':'RETRY_SAFE_READ', 'tool':name, 'args':checked}
                    event('RETRY_SCHEDULED', tool=name, reason=reply['error'], attempt=retries[key])
                    continue
                final = 'RETRY_EXHAUSTED' if features.tool_reliability and reply['error'] in RECOVERABLE_READ_ERRORS else reply['error']
                stop('FAILED',final)
                break
            data = reply['output']['data']
            if isinstance(data, dict) and data.get('conflict'):
                stop('NEEDS_MORE_EVIDENCE','EVIDENCE_CONFLICT')
                break
            run['confirmed_facts'] = list(tracker.facts.values())
            run['evidence_refs'] = sorted({ref for refs in tracker.provenance.values() for ref in refs})
            run['pending_questions'] = [{'invoice_id':i, 'question':question} for i,fact in tracker.facts.items()
                                        for question in fact['unknowns']]
            run['progress'] = tracker.completion()
            pending = [i for i in task.invoice_ids if i not in run['progress']['completed']]
            global_changed = tracker.semantic() != before_global
            event('PROGRESS', invoice=invoice, invoice_changed=tracker.semantic(invoice)!=before_local,
                  global_changed=global_changed, state=tracker.snapshot())
            if features.state_no_progress:
                decision = watchdog.observe(global_changed, pending)
                if decision == 'SWITCH_OR_SUPPLEMENT':
                    run['harness_feedback'] = {'kind':decision,'pending':pending,
                                               'prefer':next((i for i in pending if i!=invoice), pending[0])}
                    event('NO_PROGRESS_INTERVENTION', feedback=run['harness_feedback'])
                elif decision == 'CLASSIFY_INVESTIGATED':
                    stop(*classify(run['progress'],task.invoice_ids,'MODEL_STOP_INCOMPLETE'))
                    event('NO_PROGRESS_ALREADY_INVESTIGATED')
                elif decision == 'NO_PROGRESS':
                    stop('FAILED','NO_PROGRESS')
            elif fingerprints[stamp] > budget.no_progress_limit:
                stop('FAILED','NO_PROGRESS')
    except Exception as exc:
        stop('FAILED','HARNESS_'+type(exc).__name__)
        event('ERROR', stage='harness', error=type(exc).__name__)
    finally:
        worker.close()
        telemetry.finish_pending(model)
    run['proposals'] = [{'id':run['run_id']+':'+i,'invoice_id':i,'status':'PENDING_REVIEW',
                         'evidence_refs':tracker.facts[i]['evidence_refs'],'kind':'REVIEW_RECOMMENDATION'}
                        for i in run['progress']['completed']]
    run['task_phase'] = ('SYSTEM_FAILURE' if run['execution_status'] in ('FAILED','BUDGET_EXHAUSTED')
                         else 'INVESTIGATED' if len(run['progress']['completed']) == len(task.invoice_ids)
                         else 'INVESTIGATION_INCOMPLETE')
    run['metrics'] = {**dict(counts), 'elapsed_ms':(perf_counter_ns()-started)/1e6}
    event('STOP',status=run['execution_status'], reason=run['termination_reason'])
    return run
