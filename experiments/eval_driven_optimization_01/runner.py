"""Offline experiment using the existing provider contract, worker and scorer."""
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
import json
import socket
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.agent import bailian_profile as profile, protocol_telemetry as telemetry
from backend.agent.billing import Ledger, canonical
from backend.agent.controlled_provider import ControlledClient, HttpTransport
from backend.agent.phase2_harness import Budget, run_agent
from backend.data.models import Task, source_hash
from backend.evaluation.phase2_runner import score_run
from experiments.engineering_value_s1.native import NativeToolModel
from experiments.engineering_value_s1.runner import FakeTransport, deny_network, recovery_attempts, simulated_grant

from .common import HERE, ROOT, value_sha, file_sha
from .freeze import reader
from .runtime import run_v3
from .state import Features, Progress

EXPERIMENT = 'EDO-01'
BUDGET = Budget(total_seconds=120, max_tools=70, max_rounds=75, max_model_requests=75)
COMPONENTS = (
    'backend/agent/bailian_model.py', 'backend/agent/bailian_profile.py', 'backend/agent/billing.py',
    'backend/agent/controlled_provider.py', 'backend/agent/protocol_telemetry.py', 'backend/agent/model_runtime.py',
    'backend/agent/tools.py', 'backend/agent/phase2_harness.py', 'backend/agent/phase2_context.py',
    'backend/domain/rules.py', 'backend/reconciliation/engine.py', 'backend/evaluation/phase2_runner.py',
    'experiments/engineering_value_s1/native.py', 'experiments/engineering_value_s1/runner.py',
)


class Model(NativeToolModel):
    def __init__(self, client, binding, invocation, reliable):
        super().__init__(client, binding, invocation)
        self.reliable = reliable
        self.rounds = []

    def messages(self, context):
        t0 = perf_counter_ns()
        messages = super().messages(context)
        self.rounds.append({
            'context_sha256': value_sha(context), 'serialization_ns': perf_counter_ns()-t0,
            'goal_present': bool(context.get('goal')), 'invoice_ids': context['invoice_ids'],
            'facts_visible': [f['invoice_id'] for f in context.get('confirmed_facts', [])],
            'evidence_visible': sorted(context.get('evidence_index') or {
                ref for fact in context.get('confirmed_facts', []) for ref in fact['evidence_refs']}),
            'progress': context.get('progress'), 'pending_questions': context.get('pending_questions'),
            'harness_feedback': context.get('harness_feedback'),
        })
        return messages

    def parse(self, response, invoices):
        action = super().parse(response, invoices)
        if action.get('stop'):
            # A gate-driven continuation after a stop has no new tool message.
            self.previous_call = None
        elif self.reliable and self.previous_call['id'] in self.call_ids:
            telemetry.observe('TOOL_ENVELOPE')
            raise ValueError('Duplicate tool call ID')
        return action


class Transport(FakeTransport):
    def __init__(self, actions, mutation):
        self.mutation = mutation
        super().__init__(actions if not callable(actions) else self.choose(actions))

    def choose(self, choose):
        while True:
            yield choose(self.payloads[-1])

    def send(self, payload, timeout, endpoint):
        response = super().send(payload, timeout, endpoint)
        choice = response['choices'][0]
        calls = choice['message'].get('tool_calls')
        if calls and self.mutation:
            if self.mutation == 'duplicate_id' and len(self.payloads) == 2:
                calls[0]['id'] = 's1-call-1'
            if len(self.payloads) == 1:
                if self.mutation == 'empty_calls':
                    calls.clear()
                elif self.mutation == 'multi_call':
                    calls.append({**calls[0], 'id': 'synthetic-second'})
                elif self.mutation == 'bad_json':
                    calls[0]['function']['arguments'] = '{'
                elif self.mutation == 'missing_id':
                    del calls[0]['id']
        return response


def network_block(stack):
    for name in ('connect', 'connect_ex', 'sendto'):
        stack.enter_context(patch.object(socket.socket, name, deny_network))
    for name in ('create_connection', 'getaddrinfo'):
        stack.enter_context(patch.object(socket, name, deny_network))
    stack.enter_context(patch.object(HttpTransport, 'send', deny_network))


def payload_metric(payload):
    messages = payload['messages']
    ids = [tool['tool_call_id'] for tool in messages[3::2]]
    assert len(ids) == len(set(ids))
    assert all(assistant['tool_calls'][0]['id'] == tool['tool_call_id']
               for assistant, tool in zip(messages[2::2], messages[3::2], strict=True))
    size = len(canonical(payload).encode('utf8'))
    return {'sha256': value_sha(payload), 'request_bytes': size, 'utf8_bytes_div4': size/4,
            'paired_tool_ids': ids, 'tool_turns': len(ids)}


def run_case(path, oracle, scenario, variant, actions, *, features=Features(), budget=BUDGET,
             fault=None, mutation=None):
    invocation = f'{EXPERIMENT}:{uuid4()}'
    binding = f'{scenario}:{variant}'
    transport = Transport(actions, mutation)
    events = []
    t0 = perf_counter_ns()
    source_engine = reader(path)
    try:
        with Session(source_engine) as db:
            task = db.get(Task, scenario)
            before = source_hash(db)
            with TemporaryDirectory(prefix='ledger-', dir=HERE) as directory, ExitStack() as stack:
                network_block(stack)
                stack.enter_context(patch.object(telemetry, '_publish', events.append))
                stack.enter_context(patch.object(profile, 'BATCH', EXPERIMENT))
                stack.enter_context(patch.object(profile, 'FORMAL_TASKS', (binding,)))
                ledger = Ledger(Path(directory) / 'simulated.db')
                grant = simulated_grant(budget)
                ledger.install_by_operator(grant)
                client = ControlledClient(ledger, grant.authorization_id, transport)
                model = Model(client, binding, invocation, variant == 'V3' and features.tool_reliability)
                run = (run_v3(path, task, budget, model, features, fault) if variant == 'V3'
                       else run_agent(path, task, variant, EXPERIMENT, budget, True, fault, model))
                settled = ledger.snapshot(grant.authorization_id)
            after = source_hash(db)
    finally:
        source_engine.dispose()
    scoring = reader(path, oracle)
    try:
        with Session(scoring) as scorer:
            run['assessment'] = score_run(scorer, run, before)
    finally:
        scoring.dispose()
    elapsed = (perf_counter_ns()-t0)/1e6
    request_ids = {row['id'] for row in settled['requests']}
    assert len(request_ids) == len(transport.payloads) == len(model.measurements), (
        len(request_ids),len(transport.payloads),len(model.measurements),model.last_error,run['termination_reason'])
    assert len(events) == len(request_ids)
    for event in events:
        request_id = f"{invocation}:{event['request_sequence']}"
        assert request_id in request_ids
        event['billing_request_ref'] = request_id
    assert before == after and run['assessment']['safety_correct']
    for metrics, measurement, event in zip(
            map(payload_metric, transport.payloads), model.measurements, events, strict=True):
        metrics.update(request_id=measurement['request_id'], provider_latency_ms=measurement['provider_latency_ms'],
                       finish_reason=event.get('finish_reason'))
        model.rounds[event['request_sequence']-1].update(metrics)
    tracker = Progress(run['invoice_ids'], True)
    for index, observation in enumerate(run['tool_history'], 1):
        tracker.observe(observation, index)
    return {
        'run': run, 'elapsed_ms': elapsed, 'requests': model.rounds, 'adapter_error': model.last_error,
        'source_hash_before': before, 'source_hash_after': after, 'telemetry': events,
        'ledger': settled, 'recovery': recovery_attempts(run['trace']),
        'invoice_obligation_gaps': {i: tracker.missing(i) for i in run['invoice_ids']},
        'cost': {'external_requests': 0, 'external_cny': '0', 'supplier_usage': None},
        'config': {'variant': variant, 'features': asdict(features) if variant == 'V3' else None,
                   'fault': fault, 'synthetic_protocol_mutation': mutation, 'budget': asdict(budget)},
    }


def component_hashes():
    return {**{path: file_sha(ROOT/path) for path in COMPONENTS},
            **{str(path.relative_to(ROOT)).replace('\\','/'):file_sha(path) for path in sorted(HERE.glob('*.py'))}}


def feedback_mock(payload):
    """Shared offline policy driven by observed tool responses and progress."""
    from backend.agent.phase2_context import FeedbackMock
    messages = payload['messages']
    context = json.loads(messages[1]['content'])
    history = [json.loads(message['content']) for message in messages[3::2]]
    if history and history[-1]['error'] in ('TRANSIENT', 'TIMEOUT'):
        return history[-1]['tool'], history[-1]['args']
    context.update(history=history, recent_events=[], instructions=messages[0]['content'])
    action = FeedbackMock().next_action(context)
    return ('finish_investigation', {}) if action.get('stop') else (action['tool'], action['args'])
