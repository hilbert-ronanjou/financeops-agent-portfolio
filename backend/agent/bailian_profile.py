"""Reviewed FINANCEOPS-LLM-01 text-only PAYG billing and protocol bounds."""
import re

PROVIDER = 'aliyun-bailian'
MODEL = 'qwen3.8-flash'
BATCH = 'FINANCEOPS-LLM-01'
PROFILE = 'bailian-beijing-text-payg-v1'
SCENARIOS = ('HOLDOUT-01', 'HOLDOUT-09', 'HOLDOUT-12', 'HOLDOUT-11', 'HOLDOUT-13', 'HOLDOUT-14')
VARIANTS = ('B1', 'V1', 'V2')
FORMAL_TASKS = tuple(f'{scenario}:{variant}' for scenario in SCENARIOS for variant in VARIANTS)
PREFLIGHT = 'PREFLIGHT'
RATES = ('0.8', '0.1', '2.7', '0')
INPUT_BOUND = 991808
OUTPUT_LIMIT = 2000
OUTPUT_BOUND = 2010  # Provider documents up to 10 tokens of output-limit variance.
REQUEST_CAP = '0.7988734'
BATCH_CAP = '25'
TASK_CAP = '2'
TASK_REQUESTS = 100
REQUEST_TIMEOUT = 30
PRICE_URL = 'https://help.aliyun.com/zh/model-studio/qwen3-8-flash'
CHAT_URL = 'https://help.aliyun.com/en/model-studio/qwen-api-via-openai-chat-completions'
BASE = r'https://(?:dashscope\.aliyuncs\.com|[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)/compatible-mode/v1'
PARAMETERS = {
    'enable_thinking': False,
    'temperature': 0,
    'tool_choice': 'auto',
    'parallel_tool_calls': False,
    'stream': False,
    'max_completion_tokens': OUTPUT_LIMIT,
}


def endpoint_for(base_url):
    if not re.fullmatch(BASE, base_url):
        raise ValueError('UNAPPROVED_BEIJING_BASE_URL')
    return base_url + '/chat/completions'


def validate_payload(payload, input_bound, output_bound):
    if (input_bound, output_bound) != (INPUT_BOUND, OUTPUT_BOUND):
        raise PermissionError('NO_VERIFIED_TOKEN_BOUND')
    if set(payload) != {'model', 'messages', 'tools', *PARAMETERS}:
        raise PermissionError('UNSUPPORTED_PAYLOAD_FIELD')
    if any(type(payload[key]) is not type(value) or payload[key] != value
           for key, value in PARAMETERS.items()):
        raise PermissionError('UNSUPPORTED_BILLING_MODE')
    messages = payload['messages']
    if not isinstance(messages, list) or len(messages) < 2:
        raise PermissionError('INVALID_MESSAGE_SEQUENCE')
    if [m.get('role') for m in messages[:2]] != ['system', 'user']:
        raise PermissionError('INVALID_MESSAGE_SEQUENCE')
    if len(messages) % 2:
        raise PermissionError('INVALID_MESSAGE_SEQUENCE')
    for message in messages[:2]:
        if set(message) != {'role', 'content'} or not isinstance(message['content'], str):
            raise PermissionError('TEXT_ONLY_BILLING')
    for assistant, tool in zip(messages[2::2], messages[3::2]):
        calls = assistant.get('tool_calls')
        if (set(assistant) != {'role', 'content', 'tool_calls'}
                or assistant['role'] != 'assistant'
                or not isinstance(assistant['content'], str)
                or not isinstance(calls, list) or len(calls) != 1
                or set(tool) != {'role', 'tool_call_id', 'content'}
                or tool['role'] != 'tool' or not isinstance(tool['content'], str)):
            raise PermissionError('INVALID_TOOL_FEEDBACK')
        call = calls[0]
        if (set(call) != {'type', 'id', 'function', 'index'} or call['type'] != 'function'
                or type(call['index']) is not int or call['index'] != 0
                or not isinstance(call['id'], str) or not call['id']
                or call['id'] != tool['tool_call_id']
                or set(call['function']) != {'name', 'arguments'}
                or any(not isinstance(v, str) for v in call['function'].values())):
            raise PermissionError('INVALID_TOOL_FEEDBACK')


def normalize_usage(usage):
    """Accept the documented text breakdown without counting text or reasoning twice."""
    if not isinstance(usage, dict):
        raise ValueError('USAGE_INVALID')
    result = dict(usage)
    for key, total_key, optional in (
            ('prompt_tokens_details', 'prompt_tokens', {'cached_tokens'}),
            ('completion_tokens_details', 'completion_tokens', {'reasoning_tokens'})):
        details = usage.get(key)
        if details is None:
            continue
        if not isinstance(details, dict):
            raise ValueError('USAGE_INVALID')
        normalized = {}
        for name, value in details.items():
            if name in optional:
                if value is not None:
                    normalized[name] = value
            elif name == 'text_tokens':
                if value is not None and (type(value) is not int or value != usage.get(total_key)):
                    raise ValueError('NON_TEXT_USAGE')
            elif name in {'audio_tokens', 'image_tokens', 'video_tokens', 'cache_creation_input_tokens'}:
                if value is not None and (type(value) is not int or value != 0):
                    raise ValueError('UNSUPPORTED_BILLING_CATEGORY')
            elif name != 'cache_creation' or value is not None:
                raise ValueError('UNKNOWN_USAGE_CATEGORY')
        result[key] = normalized
    return result
