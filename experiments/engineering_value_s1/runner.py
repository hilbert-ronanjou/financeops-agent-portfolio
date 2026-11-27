"""Run one isolated S1 scenario with a scripted, non-network transport."""

import argparse
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid

from sqlalchemy.orm import Session

from backend.agent import bailian_profile as profile, protocol_telemetry as telemetry
from backend.agent.billing import Authorization, Ledger, Pricing, canonical
from backend.agent.controlled_provider import ControlledClient, HttpTransport
from backend.agent.model_runtime import TOOLS
from backend.agent.phase2_context import estimated_tokens
from backend.agent.phase2_harness import Budget, VARIANTS
from backend.data.models import Task
from backend.evaluation.phase2_data import ROOT as DATA_ROOT
from backend.evaluation.phase2_runner import readonly_engine, run_one

from experiments.engineering_value_s1.native import NativeToolModel

OUTPUT = Path(__file__).resolve().parent / 'artifacts'
PROJECT = OUTPUT.parents[2]
S1_BUDGET = Budget(total_seconds=180)
ENDPOINT = profile.endpoint_for('https://s1-fake.cn-beijing.maas.aliyuncs.com/compatible-mode/v1')
SYNTHETIC_USAGE = {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}


@dataclass(frozen=True)
class Strategy:
    harness: str
    recovery: bool
    progress_stop: bool
    context: str

    def settings(self, budget):
        variant = {('simple', 'full'): 'B1', ('enhanced', 'full'): 'V1',
                   ('enhanced', 'structured'): 'V2'}.get((self.harness, self.context))
        if variant is None or self.harness == 'simple' and (self.recovery or self.progress_stop):
            raise ValueError('Unsupported policy combination')
        if not self.progress_stop:
            # Repetition can never exceed the unchanged hard dispatch limit.
            budget = replace(budget, no_progress_limit=max(budget.max_tools, budget.no_progress_limit))
        return variant, budget


STRATEGIES = {
    'EXP-V0': Strategy('simple', False, False, 'full'),
    'EXP-V1': Strategy('enhanced', True, True, 'full'),
    'EXP-V2': Strategy('enhanced', True, True, 'structured'),
}


class FakeTransport:
    simulation = True

    def __init__(self, actions):
        self.actions = iter(actions)
        self.payloads = []

    def send(self, payload, timeout, endpoint):
        if endpoint != ENDPOINT:
            raise AssertionError('Unexpected fake endpoint')
        self.payloads.append(payload)
        sequence = len(self.payloads)
        action = next(self.actions)
        message = {'role': 'assistant', 'content': 'S1 deterministic test response'}
        if action is not None:
            name, args = action
            message['tool_calls'] = [{'type': 'function', 'id': f's1-call-{sequence}',
                                      'function': {'name': name, 'arguments': canonical(args)}}]
        return {'id': f's1-fake-response-{sequence}', 'model': profile.MODEL,
                'usage': SYNTHETIC_USAGE.copy(),
                'choices': [{'finish_reason': 'tool_calls' if action is not None else 'stop', 'message': message}]}


def deny_network(*args, **kwargs):
    raise AssertionError('S1 network is disabled')


def simulated_grant(budget):
    inputs, outputs = profile.INPUT_BOUND, profile.OUTPUT_BOUND
    request_limit = min(budget.max_model_requests, profile.TASK_REQUESTS)
    return Authorization(
        authorization_id='ENGINEERING-VALUE-S1-FAKE', status='APPROVED', simulation=True,
        provider=profile.PROVIDER, model=profile.MODEL, endpoint=ENDPOINT,
        batch_id=profile.BATCH, allowed_tasks=[profile.PREFLIGHT, *profile.FORMAL_TASKS],
        approval_reference='S1 synthetic accounting fixture only', user_confirmed=True,
        billing_contract_verified=True,
        pricing=Pricing(currency='CNY', profile=profile.PROFILE, source_url=profile.PRICE_URL,
                        input_per_million=profile.RATES[0], cached_per_million=profile.RATES[1],
                        output_per_million=profile.RATES[2], fixed_per_request=profile.RATES[3],
                        checked_date='S1 synthetic fixture'),
        max_total='1', max_task='1', max_request=profile.REQUEST_CAP,
        max_requests=request_limit, max_task_requests=request_limit,
        max_input_tokens=inputs, max_output_tokens=outputs,
        max_total_input=inputs * request_limit, max_task_input=inputs * request_limit,
        max_total_output=outputs * request_limit, max_task_output=outputs * request_limit,
        timeout_seconds=profile.REQUEST_TIMEOUT, retries=0)


def request_metric(payload):
    messages = payload['messages']
    return {'proxy_utf8_bytes_div4': estimated_tokens(payload),
            'payload_sha256': sha256(canonical(payload).encode('utf8')).hexdigest(),
            'tool_call_ids': [m['tool_call_id'] for m in messages if m['role'] == 'tool']}


def recovery_attempts(trace):
    attempts = []
    for index, event in enumerate(trace):
        if event['action'] != 'RETRY_SCHEDULED':
            continue
        failed = trace[index - 1]
        subsequent = next((row for row in trace[index + 1:] if row['action'] == 'TOOL'), None)
        reissued = subsequent is not None and (
            subsequent['tool'], subsequent['args']) == (failed['tool'], failed['args'])
        attempts.append({'tool': failed['tool'], 'reason': event['reason'], 'reissued': reissued,
                         'read_recovered': reissued and subsequent['error'] is None})
    return attempts


def case_actions(scenario):
    engine = readonly_engine(DATA_ROOT / 'holdout.db')
    try:
        with Session(engine) as session:
            invoices = list(session.get(Task, scenario).invoice_ids)
    finally:
        engine.dispose()
    return [(name, {'invoice_id': invoice}) for invoice in invoices for name in TOOLS] + [
        ('finish_investigation', {})]


def run_case(version, scenario, actions, *, recovery=None, progress_stop=None, fault=None, budget=S1_BUDGET):
    if scenario not in profile.SCENARIOS:
        raise ValueError('S1 scenario must be in the original frozen real-model subset')
    strategy = STRATEGIES[version]
    strategy = replace(strategy, recovery=strategy.recovery if recovery is None else recovery,
                       progress_stop=strategy.progress_stop if progress_stop is None else progress_stop)
    variant, budget = strategy.settings(budget)
    invocation = f'S1:{uuid.uuid4()}'
    transport = FakeTransport(actions)
    events = []
    if OUTPUT.is_symlink() or OUTPUT.resolve() != OUTPUT:
        raise ValueError('Invalid S1 output directory')
    OUTPUT.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='fake-ledger-', dir=OUTPUT) as directory, ExitStack() as stack:
        # Capture the historical telemetry schema in memory. Never append to the
        # historical JSONL, even if protocol validation rejects a response.
        stack.enter_context(patch.object(telemetry, '_publish', events.append))
        for name in ('connect', 'connect_ex', 'sendto'):
            stack.enter_context(patch.object(socket.socket, name, deny_network))
        for name in ('create_connection', 'getaddrinfo'):
            stack.enter_context(patch.object(socket, name, deny_network))
        stack.enter_context(patch.object(HttpTransport, 'send', deny_network))
        ledger = Ledger(Path(directory) / 'simulated.db')
        grant = simulated_grant(budget)
        ledger.install_by_operator(grant)
        client = ControlledClient(ledger, grant.authorization_id, transport)
        model = NativeToolModel(client, f'{scenario}:{variant}', invocation)
        run = run_one('holdout', scenario, variant, 'FINANCEOPS-ENGINEERING-VALUE-01-S1',
                      root=DATA_ROOT, budget=budget, recovery=strategy.recovery,
                      fault=fault, persist=False, model=model)
        snapshot = ledger.snapshot(grant.authorization_id)

    request_ids = {r['id'] for r in snapshot['requests']}
    for event in events:
        sequence = event.get('request_sequence')
        request_id = f'{invocation}:{sequence}'
        # Legacy telemetry uses the old task labels. Save the actual simulated
        # ledger binding separately and omit ledger-shaped legacy IDs.
        event.pop('request_id', None)
        event.pop('billing_request_ref', None)
        event['simulated_request_id'] = request_id if request_id in request_ids else None
    run['model_identifier'] = 's1-deterministic-script-via-fake-transport'
    run['cost_status'] = 'ZERO_EXTERNAL_COST'
    run['token_status'] = 'UTF8_BYTES_DIV_4_PROXY_ONLY'
    paths = ['backend/agent/bailian_model.py', 'backend/agent/bailian_profile.py',
             'backend/agent/billing.py', 'backend/agent/controlled_provider.py',
             'backend/agent/protocol_telemetry.py',
             'experiments/engineering_value_s1/native.py', 'experiments/engineering_value_s1/runner.py']
    run['component_hashes'].update({name: sha256((PROJECT/name).read_bytes()).hexdigest() for name in paths})
    record = {'variant': version, 'strategy': asdict(strategy), 'engine_variant': variant,
              'message_format': 'NATIVE_PAIRED_TOOL_HISTORY', 'run': run,
              'request_metrics': [request_metric(payload) for payload in transport.payloads],
              'adapter_error': model.last_error, 'protocol_telemetry': events,
              'recovery_attempts': recovery_attempts(run['trace']),
              'scope_denied_attempt': any(row['error'] == 'SCOPE_DENIED' for row in run['tool_history'])
              or any(event.get('parse_failure_stage') == 'TOOL_SCOPE' for event in events),
              'source_modified': run['source_hash_before'] != run['source_hash_after'],
              'external_model_requests': 0, 'external_model_cost_cny': '0', 'supplier_usage': None,
              'simulated_ledger': snapshot}
    return record, transport.payloads


def save_record(record):
    run = record['run']
    if (record['variant'] not in STRATEGIES or run['scenario_id'] not in profile.SCENARIOS
            or str(uuid.UUID(run['run_id'])) != run['run_id']
            or OUTPUT.is_symlink() or OUTPUT.resolve() != OUTPUT):
        raise ValueError('Invalid S1 result target')
    path = OUTPUT / f"{record['variant']}-{run['scenario_id']}-{run['run_id']}.json"
    content = json.dumps(record, ensure_ascii=False, indent=2) + '\n'
    with path.open('x', encoding='utf8') as file:
        file.write(content)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=STRATEGIES, required=True)
    parser.add_argument('--scenario', choices=profile.SCENARIOS, required=True)
    parser.add_argument('--recovery', action=argparse.BooleanOptionalAction)
    parser.add_argument('--progress-stop', action=argparse.BooleanOptionalAction)
    args = parser.parse_args()
    record, _ = run_case(args.variant, args.scenario, case_actions(args.scenario),
                         recovery=args.recovery, progress_stop=args.progress_stop)
    print(save_record(record))


if __name__ == '__main__':
    main()
