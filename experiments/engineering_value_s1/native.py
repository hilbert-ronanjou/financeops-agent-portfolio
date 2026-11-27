"""Native conversation serialization for the shared, frozen Bailian adapter."""

from copy import deepcopy
import json

from backend.agent.bailian_model import BailianToolModel, PROMPT
from backend.agent.billing import canonical


def selected_turns(observations, history, recent):
    """Match ordered observations and union their positions with the recent suffix."""
    start = len(observations) - len(recent)
    if start < 0 or observations[start:] != recent:
        raise ValueError('S1_RECENT_OBSERVATION_MISMATCH')
    positions = set(range(start, len(observations)))
    cursor = 0
    for entry in history:
        while cursor < len(observations) and observations[cursor] != entry:
            cursor += 1
        if cursor == len(observations):
            raise ValueError('S1_HISTORY_OBSERVATION_MISMATCH')
        positions.add(cursor)
        cursor += 1
    return sorted(positions)


class NativeToolModel(BailianToolModel):
    """Reuse request, response validation and tool scope; change only messages."""

    def __init__(self, client, task_id, invocation):
        super().__init__(client, task_id)
        self.invocation = invocation
        self.turns = []
        self.call_ids = set()

    def messages(self, context):
        selected = {k: v for k, v in context.items() if k != 'instructions'}
        history = selected.pop('history')
        recent = selected.pop('recent_events', None)
        if self.previous_call is not None:
            call = self.previous_call
            feedback = recent if recent is not None else history
            if not feedback:
                raise ValueError('S1_TOOL_RESULT_MISSING')
            observation = feedback[-1]
            function = call['function']
            if (observation['tool'], observation['args']) != (function['name'], json.loads(function['arguments'])):
                raise ValueError('S1_TOOL_RESULT_MISMATCH')
            if call['id'] in self.call_ids:
                raise ValueError('S1_DUPLICATE_TOOL_CALL_ID')
            self.call_ids.add(call['id'])
            self.turns.append((deepcopy(call), self.previous_content, deepcopy(observation)))

        observations = [observation for _, _, observation in self.turns]
        if recent is None:
            if observations != history:
                raise ValueError('S1_FULL_HISTORY_OBSERVATION_MISMATCH')
            positions = range(len(self.turns))
        else:
            positions = selected_turns(observations, history, recent)

        # Plan revisions still carry their reasons, evidence and state. Their
        # raw tool observation already has a native role in the transcript.
        if 'plans' in selected:
            selected['plans'] = [{k: v for k, v in change.items() if k != 'observation'}
                                 for change in selected['plans']]
        messages = [
            {'role': 'system', 'content': context['instructions'] + PROMPT},
            {'role': 'user', 'content': canonical(selected)},
        ]
        for position in positions:
            call, content, observation = self.turns[position]
            messages.extend((
                {'role': 'assistant', 'content': content, 'tool_calls': [call]},
                {'role': 'tool', 'tool_call_id': call['id'], 'content': canonical(observation)},
            ))
        return messages
