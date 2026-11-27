"""Bailian function turns for the existing Phase 2 context and Harness."""
import json

from backend.agent import bailian_profile as profile
from backend.agent import protocol_telemetry as telemetry
from backend.agent.billing import canonical
from backend.agent.controlled_provider import ProviderFailure
from backend.agent.model_runtime import TOOLS
from backend.agent.tools import ToolInput

PROMPT = (
    '每轮最多调用一个函数。根据当前计划和已提供的观察推进核查，避免重复读取。'
    '必要核查已完成或证据无法补足时，调用 finish_investigation。'
)
TOOL_DESCRIPTIONS = (
    '读取发票与供应商标识', '读取发票关联采购订单', '读取关联收货记录',
    '读取任务范围内付款记录', '读取任务范围内退款记录', '查询银行流水候选',
    '查询供应商别名证据', '执行确定性采购、收货与发票三单匹配',
    '计算已付款、退款、净付款及余额', '读取任务范围内证据',
)
SCHEMAS = [
    {'type': 'function', 'function': {
        'name': name, 'description': description,
        'parameters': ToolInput.model_json_schema()}}
    for name, description in zip(TOOLS, TOOL_DESCRIPTIONS, strict=True)
]
SCHEMAS.append({'type': 'function', 'function': {
    'name': 'finish_investigation', 'description': '停止核查，保留人工待审与未解决事项',
    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}})


class BailianToolModel:
    def __init__(self, client, task_id, *, preflight=False):
        self.client = client
        self.task_id = task_id
        self.invocation = f'{profile.BATCH}:{task_id}'
        self.schemas = [SCHEMAS[0], SCHEMAS[-1]] if preflight else SCHEMAS
        self.previous_call = None
        self.previous_content = ''
        self.measurements = []
        self.last_error = None
        self.sequence = 0
        self.protocol_run_id = telemetry.UNKNOWN
        self.protocol_pending = None

    def messages(self, context):
        selected = {k: v for k, v in context.items() if k != 'instructions'}
        feedback = []
        if self.previous_call:
            call = self.previous_call
            observations = selected.get('recent_events') or selected.get('history', [])
            if not observations:
                raise ValueError('TOOL_RESULT_MISSING')
            observation = observations[-1]
            function = call['function']
            if (observation['tool'], observation['args']) != (
                    function['name'], json.loads(function['arguments'])):
                raise ValueError('TOOL_RESULT_MISMATCH')
            # Send the latest observation once as a native tool message. Earlier
            # observations and all structured facts stay under the frozen selector.
            for key in ('history', 'recent_events'):
                entries = selected.get(key)
                if entries and entries[-1] == observation:
                    selected[key] = entries[:-1]
            feedback = [
                {'role': 'assistant', 'content': self.previous_content, 'tool_calls': [call]},
                {'role': 'tool', 'tool_call_id': call['id'], 'content': canonical(observation)},
            ]
        return [
            {'role': 'system', 'content': context['instructions'] + PROMPT},
            {'role': 'user', 'content': canonical(selected)},
            *feedback,
        ]

    def next_action(self, context):
        token = telemetry.begin(self)
        action = None
        try:
            telemetry.observe('REQUEST_PREPARATION')
            payload = {
                'model': profile.MODEL, 'messages': self.messages(context),
                'tools': self.schemas, **profile.PARAMETERS,
            }
            self.sequence += 1
            telemetry.observe('REQUEST_OR_BILLING')
            result = self.client.request(
                request_id=f'{self.invocation}:{self.sequence}', run_id=self.invocation,
                task_id=self.task_id, batch_id=profile.BATCH, model=profile.MODEL,
                payload=payload, input_bound=profile.INPUT_BOUND, output_limit=profile.OUTPUT_BOUND,
            )
            self.measurements.append(result['measurement'])
            action = self.parse(result['response'], context['invoice_ids'])
            return action
        except (PermissionError, ProviderFailure) as exc:
            self.last_error = str(exc)
            telemetry.failed(exc, 'PROVIDER_OR_GATE')
            raise
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self.last_error = 'MODEL_TOOL_PROTOCOL_ERROR'
            telemetry.failed(exc, self.last_error)
            raise ProviderFailure(self.last_error) from None
        finally:
            telemetry.end(self, token, action)

    def parse(self, response, invoice_ids):
        telemetry.observe('CHOICE')
        choice, = response['choices']
        telemetry.observe('MESSAGE')
        message = choice['message']
        if message['role'] != 'assistant':
            raise ValueError('Unexpected response role')
        calls = message.get('tool_calls')
        note = message.get('content')
        if note is not None and not isinstance(note, str):
            raise ValueError('Unexpected response content')
        telemetry.observe('FINISH_REASON_AND_TOOL_LIST')
        if choice['finish_reason'] == 'stop' and calls in (None, []) and note:
            return {'stop': True, 'note': note}
        if choice['finish_reason'] != 'tool_calls' or not isinstance(calls, list):
            raise ValueError('Unexpected response finish reason')
        telemetry.observe('TOOL_CALL_COUNT')
        call, = calls
        telemetry.observe('FUNCTION_FIELDS')
        name = call['function']['name']
        arguments = call['function']['arguments']
        telemetry.observe('ARGUMENT_JSON')
        args = json.loads(arguments)
        telemetry.observe('ARGUMENTS_DECODED', args)
        telemetry.observe('TOOL_ENVELOPE')
        if call['type'] != 'function' or not isinstance(call['id'], str) or not call['id']:
            raise ValueError('Unexpected tool call envelope')
        telemetry.observe('TOOL_REGISTRY')
        if name not in {schema['function']['name'] for schema in self.schemas}:
            raise ValueError('Unregistered tool')
        if name == 'finish_investigation':
            telemetry.observe('FINISH_SCHEMA')
            if args != {}:
                raise ValueError('Unexpected finish arguments')
            telemetry.observe('SCHEMA_PASSED')
            return {'stop': True, 'note': note}
        telemetry.observe('ARGUMENT_SCHEMA')
        args = ToolInput.model_validate(args).model_dump()
        telemetry.observe('SCHEMA_PASSED')
        telemetry.observe('TOOL_SCOPE')
        if args['invoice_id'] not in invoice_ids:
            raise ValueError('Tool argument outside task scope')
        self.previous_call = {
            'id': call['id'], 'type': 'function', 'index': 0, 'function': {'name': name, 'arguments': arguments},
        }
        self.previous_content = note or ''
        return {'tool': name, 'args': args, 'note': note}
