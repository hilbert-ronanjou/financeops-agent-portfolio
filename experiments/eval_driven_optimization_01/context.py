"""Select lossless financial summaries and a bounded native working history."""
from copy import deepcopy

from backend.agent.phase2_context import INSTRUCTIONS, select_context

from .common import value_sha


def optimized(state):
    completed = set(state['progress']['completed'])
    # Keep focus on the latest unfinished invoice if possible; always keep the newest feedback pair.
    recent = state['tool_history'][-2:]
    last_invoice = recent[-1]['args']['invoice_id'] if recent else None
    active = last_invoice if last_invoice and last_invoice not in completed else next(
        (i for i in state['invoice_ids'] if i not in completed), None)
    selected = {}
    for index, row in enumerate(state['tool_history']):
        if row['args']['invoice_id'] == active and not row['error']:
            selected.setdefault(value_sha(row), (index, row))
    history = [row for _, row in sorted(selected.values(), key=lambda item: item[0])]
    evidence_index = {}
    for invoice, refs in state['provenance'].items():
        for evidence_id, source in refs.items():
            entry = evidence_index.setdefault(evidence_id, {'invoices': [], 'first_observed': source})
            entry['invoices'].append(invoice)
            if source['dispatch'] < entry['first_observed']['dispatch']:
                entry['first_observed'] = source
    result = {key: deepcopy(state[key]) for key in
              ('goal','invoice_ids','plan','confirmed_facts','pending_questions','progress','working_state')}
    for invoice in result['working_state'].values():
        invoice.pop('evidence_ids')
    return {**result, 'instructions': INSTRUCTIONS, 'evidence_index': evidence_index,
            'history': deepcopy(history), 'recent_events': deepcopy(recent), 'active_invoice': active}


def context_for(state, strategy):
    context = optimized(state) if strategy == 'optimized' else select_context(state, strategy)
    if state.get('harness_feedback') is not None:
        context['harness_feedback'] = deepcopy(state['harness_feedback'])
    return deepcopy(context)
