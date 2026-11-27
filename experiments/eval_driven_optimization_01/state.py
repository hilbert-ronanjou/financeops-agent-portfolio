"""Observation-backed progress and bounded intervention, without answer access."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from .common import value_sha


@dataclass(frozen=True)
class Features:
    completion_gate: bool = True
    state_progress: bool = True
    state_no_progress: bool = True
    tool_reliability: bool = True
    context: str = 'optimized'

    def __post_init__(self):
        if (self.completion_gate or self.state_no_progress or self.context == 'optimized') and not self.state_progress:
            raise ValueError('Gate, state-aware watchdog and optimized context require observation-backed state')
        if self.context not in ('full', 'structured', 'optimized'):
            raise ValueError('Unknown context strategy')


FACT_TOOLS = frozenset(('run_three_way_match', 'calculate_payment_balance'))
FACT_KEYS = frozenset(('invoice_id', 'gross', 'paid', 'refunded', 'net_paid', 'balance',
                      'payment_status', 'match_status', 'issues', 'unknowns', 'evidence_refs'))


class Progress:
    def __init__(self, invoice_ids, state_aware):
        self.ids = tuple(invoice_ids)
        self.state_aware = state_aware
        self.invoices = {}
        self.facts = {}
        self.seen = {i: set() for i in self.ids}
        self.provenance = {i: {} for i in self.ids}
        self.attempts = Counter()

    def observe(self, row, step):
        invoice = row['args']['invoice_id']
        name = row['tool']
        self.attempts[invoice] += 1
        if row['error']:
            return
        self.seen[invoice].add(name)
        output = row['output']
        for ref in output['evidence_refs']:
            # Per-invoice observation provenance, not a claim of relevance to a given invoice.
            self.provenance[invoice].setdefault(ref, {'tool': name, 'dispatch': step})
        data = output['data']
        if name == 'get_invoice' and isinstance(data, dict) and data.get('id') == invoice:
            self.invoices.setdefault(invoice, data)
        acceptable = FACT_TOOLS if self.state_aware else {'calculate_payment_balance'}
        if (name in acceptable and isinstance(data, dict) and FACT_KEYS <= data.keys()
                and data['invoice_id'] == invoice):
            self.facts[invoice] = data

    def missing(self, invoice):
        document = self.invoices.get(invoice)
        fact = self.facts.get(invoice)
        missing = []
        if document is None:
            missing.append('invoice_identity')
        if fact is None:
            missing.append('verified_reconciliation')
        else:
            required = {invoice}
            if document and document.get('po_id'):
                required.add(document['po_id'])
            if not required.issubset(fact['evidence_refs']):
                missing.append('primary_evidence')
        return missing

    def legacy_complete(self, invoice):
        fact = self.facts.get(invoice)
        if not fact:
            return False
        document = self.invoices.get(invoice, {})
        needed = {'get_invoice','run_three_way_match','get_evidence'}
        if not document.get('supplier_id'):
            needed.add('search_supplier_aliases')
        if fact['payment_status'] == 'PENDING' or fact['duplicate_candidates']:
            needed.add('search_bank_transactions')
        if fact['paid'] != '0.00':
            needed.add('get_refund_records')
        return needed.issubset(self.seen[invoice])

    def completion(self):
        complete = [i for i in self.ids if
                    (not self.missing(i) if self.state_aware else self.legacy_complete(i))]
        return {'completed': complete, 'unresolved': [i for i in complete if self.facts[i]['unknowns']]}

    def compact(self):
        return {i: {'attempts': self.attempts[i], 'executed_ok': sorted(self.seen[i]),
                    'fact_verified': i in self.facts, 'missing': self.missing(i),
                    'unknowns': self.facts.get(i, {}).get('unknowns', []),
                    'evidence_ids': sorted(self.provenance[i])} for i in self.ids}

    def semantic(self, invoice=None):
        targets = (invoice,) if invoice else self.ids
        return value_sha({i: {'invoice_confirmed': i in self.invoices, 'fact': self.facts.get(i),
                             'evidence_ids': sorted(self.provenance[i]), 'missing': self.missing(i)}
                          for i in targets})

    def snapshot(self):
        return deepcopy(self.compact())


class Watchdog:
    def __init__(self, limit):
        self.limit = limit
        self.stale = 0
        self.nudged = False

    def observe(self, changed, unresolved):
        if changed:
            self.stale = 0
            self.nudged = False
            return None
        self.stale += 1
        if self.stale <= self.limit:
            return None
        if not unresolved:
            return 'CLASSIFY_INVESTIGATED'
        if not self.nudged:
            self.nudged = True
            return 'SWITCH_OR_SUPPLEMENT'
        return 'NO_PROGRESS'
