"""Invoice scheduling over trusted observations and a pre-authorized relation graph."""
from dataclasses import dataclass

from experiments.eval_driven_optimization_01.state import Progress

RELATED_READS = {
    'shared_po': frozenset(('get_purchase_order','get_receipts','get_evidence')),
    'shared_payment': frozenset(('get_payment_records','get_refund_records','search_bank_transactions','get_evidence')),
    'possible_duplicate': frozenset(('get_payment_records','search_bank_transactions','get_evidence')),
    'shared_evidence': frozenset(('get_evidence',)),
}


@dataclass(frozen=True)
class Policy:
    program_switch: bool = True
    local_gate: bool = True
    local_stop: bool = True


class Scheduler:
    def __init__(self, scope, no_progress_limit, policy=Policy()):
        self.scope = scope
        self.queue = tuple(scope.invoices)
        if not self.queue or len(set(self.queue)) != len(self.queue):
            raise PermissionError('INVALID_SCHEDULE_SCOPE')
        self.progress = Progress(self.queue,True)
        self.policy = policy
        self.no_progress_limit = no_progress_limit
        self.stale_local = 0
        self.seen = 0
        self.revisits = set()
        self.active = self.queue[0] if policy.program_switch else None

    def update(self, observations):
        if len(observations) < self.seen:
            raise ValueError('SCHEDULE_HISTORY_REGRESSED')
        old = self.active
        for step,row in enumerate(observations[self.seen:],self.seen+1):
            before = self.progress.semantic()
            self.progress.observe(row,step)
            if before != self.progress.semantic():
                self.stale_local = 0
        self.seen = len(observations)
        if self.policy.program_switch:
            self.active = next((i for i in self.queue if self.progress.missing(i)),None)
        return old != self.active

    def snapshot(self):
        completion = self.progress.completion()
        return {'current_invoice':self.active,'global_scope':list(self.queue),
                'pending_invoices':[i for i in self.queue if self.progress.missing(i)],
                'lifecycle':{i:('ACTIVE' if i==self.active else
                                'INVESTIGATED_WITH_GAPS' if i in completion['unresolved'] else
                                'INVESTIGATED' if i in completion['completed'] else 'PENDING')
                             for i in self.queue},'local_unchanged_rejections':self.stale_local}

    def authorize(self, tool, invoice):
        """Global rejection is also enforced independently by the provider adapter and Toolbox."""
        if invoice not in self.queue:
            raise PermissionError('DISPATCH_SCOPE_DENIED')
        if not self.policy.program_switch or not self.policy.local_gate or invoice == self.active:
            return 'ACTIVE_OR_UNRESTRICTED',[]
        linked = [r for r in self.scope.relations if invoice in r['invoices']
                  and (self.active is None or self.active in r['invoices'])
                  and tool in RELATED_READS.get(r['kind'],())]
        target = (invoice,tool)
        if linked and target not in self.revisits and len(self.revisits)<2:
            self.revisits.add(target)
            return 'AUTHORIZED_RELATION_READ', linked
        self.stale_local += 1
        return 'SCHEDULER_LOCAL_SCOPE', linked

    def stopped(self):
        return self.policy.local_stop and self.stale_local > self.no_progress_limit
