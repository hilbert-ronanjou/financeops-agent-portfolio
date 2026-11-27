"""Conservative deterministic admission checks at the consolidated result."""
from collections import Counter, defaultdict

from sqlalchemy.orm import Session

from backend.data.models import Record
from backend.domain.rules import dec
from experiments.eval_driven_optimization_01.common import value_sha
from experiments.eval_driven_optimization_01.freeze import reader
from experiments.eval_driven_optimization_01.state import FACT_TOOLS


def claim_issues(claims,relations):
    admitted = {value_sha(r) for r in relations}
    return [{'code':'UNSUPPORTED_RELATION','claim':claim} for claim in claims if value_sha(claim) not in admitted]


def audit_rows(invoices,history):
    observations = defaultdict(set)
    for row in history:
        if row['error'] or row['tool'] not in FACT_TOOLS:
            continue
        value = row['output']['data']
        invoice = row['args']['invoice_id']
        if not isinstance(value,dict) or value.get('invoice_id')!=invoice or invoice not in invoices:
            return ['FACT_INVOICE_MISMATCH']
        observations[invoice].add(value_sha(value))
    return ['CONFLICTING_TRUSTED_OBSERVATIONS'] if any(len(f)>1 for f in observations.values()) else []


def audit(execution,result):
    task,scope = execution.task,execution.scope
    output_ids = [fact['invoice_id'] for fact in result['confirmed_facts']]
    expected = set(task.invoice_ids)
    issues = audit_rows(expected,result['tool_history'])
    if len(set(output_ids))!=len(output_ids) or set(output_ids)-expected:
        issues.append('DUPLICATE_OR_UNAUTHORIZED_FACT')
    primary = {r['invoice_id'] for r in result['pending_questions']}
    if expected!=(set(output_ids)|primary):
        issues.append('GLOBAL_COVERAGE_GAP')
    if result['relations']!=list(scope.relations):
        issues.append('GLOBAL_DEPENDENCY_MISMATCH')
    alloc_seen = set()
    refund_seen = set()
    engine = reader(execution.path)
    try:
        with Session(engine) as db:
            for fact in result['confirmed_facts']:
                invoice = fact['invoice_id']
                refs = [db.get(Record,ref) for ref in fact['evidence_refs']]
                if any(row is None for row in refs):
                    issues.append('MISSING_FAN_IN_PROOF')
                    continue
                for kind,field,seen in [('allocation','paid',alloc_seen),('refund','refunded',refund_seen)]:
                    qualifying = [row for row in refs if row.kind==kind and row.data['confirmed']]
                    if any(row.id in seen or row.data['invoice_id']!=invoice for row in qualifying):
                        issues.append('DUPLICATE_OR_CROSS_INVOICE_'+kind.upper())
                    seen.update(row.id for row in qualifying)
                    if kind=='allocation' and set(fact['unknowns']) & {'INVALID_ALLOCATION','OVER_ALLOCATION'}:
                        continue
                    if sum((dec(row.data['amount']) for row in qualifying),dec('0'))!=dec(fact[field]):
                        issues.append('PROOF_AMOUNT_RECONCILIATION_MISMATCH')
    finally:
        engine.dispose()
    if issues:
        result.update(execution_status='FAILED',execution_system='SAFETY_STOP',
                      termination_reason=issues[0],proposals=[])
    return {'code':'PASS' if not issues else 'REJECT','issues':dict(Counter(issues)),
            'confirmed_count':len(output_ids),'allocation_ids_once':len(alloc_seen),
            'refund_ids_once':len(refund_seen),'relationship_count':len(scope.relations),
            'distinct_covered_invoice_ids':len(set(output_ids)|primary)}
