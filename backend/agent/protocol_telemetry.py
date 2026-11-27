"""Private, best-effort observations of Bailian tool protocol decisions."""
import atexit
import hashlib
import hmac
import json
import logging
import re
from contextvars import ContextVar
from pathlib import Path
from queue import Queue
from threading import Lock, Thread

from pydantic import ValidationError

SCHEMA_VERSION = 'financeops-tool-protocol-v1'
DIRECTORY = Path(__file__).resolve().parents[2] / 'evidence/llm01/protocol-telemetry'
UNKNOWN = 'UNKNOWN'
MISSING = 'MISSING'
NA = 'NOT AVAILABLE'
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
TASK = re.compile(r'(?:HOLDOUT-[0-9]{2}:(?:B1|V1|V2)|PREFLIGHT)')
PARAMETERS = frozenset({'invoice_id'})
FINISH_REASONS = frozenset({'stop', 'tool_calls', 'length', 'content_filter', 'function_call'})
ERROR_TYPES = frozenset({'missing', 'extra_forbidden', 'string_type', 'string_too_short',
                         'string_too_long', 'model_type', 'dict_type'})
GATE_ERRORS = frozenset({
    'NO_ACTIVE_AUTHORIZATION', 'MONETARY_BUDGET_EXHAUSTED', 'REQUEST_MONEY_LIMIT',
    'REQUEST_COUNT_EXHAUSTED', 'TOTAL_TOKEN_LIMIT', 'UNRESOLVED_PROVIDER_REQUEST',
    'TIMEOUT', 'CANCELLED', 'RESPONSE_LOST', 'PROVIDER_ERROR', 'MODEL_MISMATCH', 'USAGE_MISSING',
    'USAGE_INVALID', 'MALFORMED_PROVIDER_RESPONSE', 'HTTP_AUTH_DENIED', 'HTTP_RATE_OR_QUOTA_LIMIT',
    'HTTP_PROVIDER_UNAVAILABLE', 'HTTP_REQUEST_REJECTED',
})
EXCEPTIONS = {ValueError: 'ValueError', TypeError: 'TypeError', KeyError: 'KeyError',
              AttributeError: 'AttributeError', json.JSONDecodeError: 'JSONDecodeError',
              ValidationError: 'ValidationError', PermissionError: 'PermissionError'}
ACTIVE = ContextVar('financeops_protocol_observation', default=None)
_queue = Queue(maxsize=128)
_lock = Lock()
_worker = None
_salt = None


def _append(filename, record):
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    with (DIRECTORY / filename).open('a', encoding='utf8') as stream:
        stream.write(json.dumps(record, ensure_ascii=True, allow_nan=False) + '\n')


def _fault(phase):
    try:
        _append('faults.jsonl', {'schema_version': SCHEMA_VERSION, 'event': 'DIAGNOSTIC_FAILURE',
                                 'stage': phase})
    except Exception:
        try:
            logging.getLogger(__name__).warning('FINANCEOPS_PROTOCOL_DIAGNOSTIC_FAILURE')
        except Exception:
            pass


def _write(record):
    try:
        _append('requests.jsonl', record)
    except Exception:
        _fault('PERSIST')


def _drain():
    while (record := _queue.get()) is not None:
        _write(record)


def _publish(record):
    global _worker
    with _lock:
        if _worker is None:
            thread = Thread(target=_drain, name='financeops-protocol-telemetry', daemon=True)
            thread.start()
            _worker = thread
    _queue.put_nowait(record)


@atexit.register
def _shutdown():
    if _worker is not None:
        try:
            _queue.put(None, timeout=0.25)
            _worker.join(timeout=2)
        except Exception:
            pass


def _safe(operation, *args):
    try:
        return operation(*args)
    except Exception:
        # Diagnostic failures must not propagate into billing or the adapter.
        try:
            _publish({'schema_version': SCHEMA_VERSION, 'event': 'DIAGNOSTIC_FAILURE',
                      'stage': 'COLLECT_OR_QUEUE'})
        except Exception:
            try:
                logging.getLogger(__name__).warning('FINANCEOPS_PROTOCOL_DIAGNOSTIC_FAILURE')
            except Exception:
                pass
        return None


def _kind(value):
    return {dict: 'object', list: 'array', str: 'string', bool: 'boolean', int: 'integer',
            float: 'number', type(None): 'null'}.get(type(value), UNKNOWN)


def _field(obj, key):
    if not isinstance(obj, dict):
        return {'present': UNKNOWN, 'type': UNKNOWN}
    return {'present': key in obj, 'type': _kind(obj[key]) if key in obj else MISSING}


def _masked_id(value):
    global _salt
    if not isinstance(value, str) or not value or len(value) > 512:
        return NA
    if _salt is None:
        from secrets import token_bytes
        _salt = token_bytes(32)
    return hmac.new(_salt, value.encode(), hashlib.sha256).hexdigest()


def _describe_call(call, allowed):
    function = call.get('function') if isinstance(call, dict) else None
    name = function.get('name') if isinstance(function, dict) else None
    registered = isinstance(name, str) and name in allowed
    return {'type': _kind(call), 'function': _field(call, 'function'),
            'function_name': name if registered else 'REDACTED' if isinstance(name, str) else NA,
            'registered_tool': registered if isinstance(name, str) else UNKNOWN,
            'function_name_field': _field(function, 'name'), 'id': _field(call, 'id'),
            'id_hmac': _masked_id(call.get('id')) if isinstance(call, dict) else NA,
            'arguments': _field(function, 'arguments'), 'argument_json_valid': NA, 'argument_root_type': NA,
            'parameter_fields': NA, 'other_parameter_field_count': NA, 'schema_valid': NA}


def _begin(model):
    _finish_pending(model)
    task = model.task_id if TASK.fullmatch(model.task_id) else UNKNOWN
    sequence = model.sequence + 1
    record = {'schema_version': SCHEMA_VERSION, 'event': 'REQUEST_PROTOCOL', 'run_id': model.protocol_run_id,
              'task_id': task.split(':')[0], 'variant': task.split(':')[-1] if ':' in task else NA,
              'request_sequence': sequence, 'request_id': f'FINANCEOPS-LLM-01:{task}:{sequence}' if task != UNKNOWN else UNKNOWN,
              'provider_response_id': NA, 'finish_reason': NA, 'http_status_class': NA,
              'outer_json_valid': UNKNOWN, 'outer_response_valid': UNKNOWN, 'choices_count': NA,
              'tool_calls': {'present': UNKNOWN, 'type': UNKNOWN}, 'tool_call_count': NA, 'calls': [],
              'parse_failure_stage': NA, 'exception_category': NA, 'exception_type': NA,
              'validation_errors': [], 'tool_dispatched': False, 'usage': NA, 'latency_ms': NA,
              'billing_state': NA, 'billing_request_ref': NA, 'settled_cost_cny': NA}
    return ACTIVE.set((record, {s['function']['name'] for s in model.schemas}))


def begin(model):
    return _safe(_begin, model)


def _observe(phase, value=None):
    active = ACTIVE.get()
    if active is None:
        return
    record, allowed = active
    if phase == 'HTTP':
        record.update(http_status_class=f'{value // 100}xx', stage='HTTP_STATUS')
    elif phase == 'HTTP_JSON':
        record.update(stage=phase, outer_json_valid=False)
    elif phase == 'OUTER_JSON':
        record['outer_json_valid'] = True
    elif phase == 'RESPONSE':
        record['stage'] = 'RESPONSE_ENVELOPE'
        record['outer_response_valid'] = False
        if isinstance(value, dict):
            response_id = value.get('id')
            if isinstance(response_id, str) and re.fullmatch('chatcmpl-' + UUID, response_id):
                record['provider_response_id'] = response_id
            choices = value.get('choices')
            record['choices_count'] = len(choices) if isinstance(choices, list) else NA
            choice = choices[0] if isinstance(choices, list) and len(choices) == 1 else None
            record['outer_response_valid'] = (
                isinstance(response_id, str) and bool(response_id)
                and isinstance(value.get('model'), str) and bool(value['model'])
                and isinstance(value.get('usage'), dict) and isinstance(choice, dict)
            )
            if isinstance(choice, dict):
                reason = choice.get('finish_reason')
                record['finish_reason'] = reason if isinstance(reason, str) and reason in FINISH_REASONS else (
                    MISSING if 'finish_reason' not in choice else UNKNOWN)
                message = choice.get('message')
                record['tool_calls'] = _field(message, 'tool_calls')
                calls = message.get('tool_calls') if isinstance(message, dict) else None
                if isinstance(calls, list):
                    record['tool_call_count'] = len(calls)
                    record['calls'] = [_describe_call(call, allowed) for call in calls[:16]]
    elif phase == 'PENDING':
        record.update(billing_state='PENDING', billing_request_ref=record['request_id'])
    elif phase == 'SETTLED':
        usage = value['usage']
        counters = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                    if type(usage.get(k)) is int}
        for group, key in (('prompt_tokens_details', 'cached_tokens'), ('completion_tokens_details', 'reasoning_tokens')):
            details = usage.get(group)
            if isinstance(details, dict) and type(details.get(key)) is int:
                counters[key] = details[key]
        record.update(usage=counters, latency_ms=value['provider_latency_ms'], billing_state='SETTLED',
                      billing_request_ref=record['request_id'], settled_cost_cny=value['settled_cost'])
    elif phase == 'ARGUMENTS_DECODED' and record['calls']:
        call = record['calls'][0]
        call.update(argument_json_valid=True, argument_root_type=_kind(value))
        if isinstance(value, dict):
            call['parameter_fields'] = {k: _kind(value[k]) for k in PARAMETERS if k in value}
            call['other_parameter_field_count'] = len(value) - len(call['parameter_fields'])
    elif phase == 'SCHEMA_PASSED' and record['calls']:
        record['calls'][0]['schema_valid'] = True
    else:
        record['stage'] = phase


def observe(phase, value=None):
    if ACTIVE.get() is not None:
        _safe(_observe, phase, value)


def _failed(exc, category):
    record, _ = ACTIVE.get()
    stage = record.get('stage', 'REQUEST_OR_BILLING')
    label = exc.args[0] if exc.args else None
    safe_category = label if category == 'PROVIDER_OR_GATE' and isinstance(label, str) and label in GATE_ERRORS else category
    record.update(parse_failure_stage=stage, exception_category=safe_category,
                  exception_type=EXCEPTIONS.get(type(exc), 'ProviderFailure' if category == 'PROVIDER_OR_GATE' else UNKNOWN))
    if record['calls']:
        if stage == 'ARGUMENT_JSON':
            record['calls'][0]['argument_json_valid'] = False
        if stage in ('ARGUMENT_SCHEMA', 'FINISH_SCHEMA'):
            record['calls'][0]['schema_valid'] = False
    if isinstance(exc, ValidationError):
        record['validation_errors'] = [
            {'type': item['type'] if item['type'] in ERROR_TYPES else 'OTHER',
             'path': [part if isinstance(part, str) and part in PARAMETERS else 'REDACTED' for part in item['loc']]}
            for item in exc.errors(include_input=False, include_context=False, include_url=False)[:16]
        ]


def failed(exc, category):
    if ACTIVE.get() is not None:
        _safe(_failed, exc, category)


def _end(model, token, action):
    record, _ = ACTIVE.get()
    ACTIVE.reset(token)
    record.pop('stage', None)
    if action is not None and action.get('tool'):
        if model.protocol_run_id == UNKNOWN:
            record['tool_dispatched'] = UNKNOWN
        model.protocol_pending = record
    else:
        _publish(record)


def end(model, token, action):
    if token is not None:
        _safe(_end, model, token, action)


def _bind_run(model, run_id):
    if hasattr(model, 'protocol_run_id'):
        model.protocol_run_id = run_id if re.fullmatch(UUID, run_id) else UNKNOWN


def bind_run(model, run_id):
    _safe(_bind_run, model, run_id)


def _dispatch(model, status):
    record = getattr(model, 'protocol_pending', None)
    if record is None:
        return
    record['tool_dispatched'] = status
    if status is True:
        _finish_pending(model)


def dispatch(model, status):
    _safe(_dispatch, model, status)


def _finish_pending(model):
    record = getattr(model, 'protocol_pending', None)
    if record is not None:
        model.protocol_pending = None
        _publish(record)


def finish_pending(model):
    _safe(_finish_pending, model)
