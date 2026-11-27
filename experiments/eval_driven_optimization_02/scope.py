"""Read source relationships and form conservative independent components."""
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from backend.data.models import Record
from backend.domain.rules import TOLERANCES, dec
from backend.reconciliation.engine import records


@dataclass(frozen=True)
class Scope:
    invoices: tuple
    permitted: dict
    relations: tuple

    def for_group(self, group):
        group = tuple(group)
        return Scope(group,{i:self.permitted[i] for i in group},
                     tuple(r for r in self.relations if set(r['invoices'])<=set(group)))

    def project(self, result, invoice):
        allowed = self.permitted[invoice]
        data = result['data']
        if isinstance(data,list):
            data = [row for row in data if isinstance(row,dict) and row.get('id') in allowed]
        elif 'id' in data and data['id'] not in allowed:
            raise PermissionError('DOCUMENT_OUTSIDE_INVOICE_SCOPE')
        refs = sorted(set(result['evidence_refs']) & allowed)
        if isinstance(data,dict) and 'evidence_refs' in data:
            if set(data['evidence_refs'])-allowed:
                raise PermissionError('RECONCILIATION_RELATION_NOT_MAPPED')
            data = {**data,'evidence_refs':refs}
        return {'data':data,'evidence_refs':refs}


def analyze(db, task):
    here = tuple(task.invoice_ids)
    permitted = {i:{i} for i in here}
    payment_owners, po_owners, relations = {}, {}, []
    for i in here:
        row = db.get(Record,i)
        if row is None or row.kind!='invoice' or row.scope!=task.id:
            raise PermissionError('INVOICE_SCOPE_MISMATCH')
        po = row.data.get('po_id')
        if po:
            po_owners.setdefault(po,set()).add(i)
    groups = {kind:records(db,task.id,kind) for kind in
              ('receipt','allocation','payment','refund','bank','alias','evidence')}
    for po, owners in po_owners.items():
        source = db.get(Record,po)
        if source and (source.kind!='po' or source.scope!=task.id):
            raise PermissionError('CROSS_TASK_PURCHASE_ORDER')
        refs = {po,*[r.id for r in groups['receipt'] if r.data['po_id']==po]}
        for i in owners:
            permitted[i].update(refs)
        add_relation(relations,'shared_po',po,owners)
    for kind in ('allocation','refund','payment'):
        for row in groups[kind]:
            data = row.data
            owner = data.get('invoice_hint' if kind=='payment' else 'invoice_id')
            if owner is not None and owner not in here:
                raise PermissionError('RELATED_INVOICE_OUTSIDE_TASK')
            if owner:
                permitted[owner].add(row.id)
                payment = data.get('payment_id') if kind!='payment' else row.id
                if payment:
                    if payment not in {p.id for p in groups['payment']}:
                        raise PermissionError('PAYMENT_OUTSIDE_SCOPE')
                    payment_owners.setdefault(payment,set()).add(owner)
    for payment,owners in payment_owners.items():
        refs = {payment,*[r.id for r in groups['bank'] if r.data.get('payment_id')==payment]}
        for i in owners:
            permitted[i].update(refs)
        add_relation(relations,'shared_payment',payment,owners)
    # Treat a plausible duplicate relation conservatively as dependent. Never confirm it here.
    for p,q in combinations(groups['payment'],2):
        pd,qd = p.data,q.data
        reference = bool(pd.get('reference') and pd['reference']==qd.get('reference'))
        amount = (pd.get('supplier_id')==qd.get('supplier_id') and dec(pd['amount'])==dec(qd['amount'])
                  and abs((date.fromisoformat(pd['date'])-date.fromisoformat(qd['date'])).days)<=TOLERANCES.duplicate_days)
        if reference or amount:
            owners = payment_owners.get(p.id,set()) | payment_owners.get(q.id,set())
            add_relation(relations,'possible_duplicate',p.id+'|'+q.id,owners)
    for record in groups['evidence']:
        ids = set(record.data.get('record_ids',[]))
        owners = {i for i,per in permitted.items() if per & ids or record.parent_id in per}
        for i in owners:
            permitted[i].add(record.id)
        add_relation(relations,'shared_evidence',record.id,owners)
    for i in here:
        source = db.get(Record,i)
        for alias in groups['alias']:
            if source.data.get('supplier_name')==alias.data.get('name'):
                permitted[i].update((alias.id,alias.data['evidence_id']))
    return Scope(here,{i:frozenset(ids) for i,ids in permitted.items()},tuple(relations))


def add_relation(relations,kind,evidence,owners):
    if len(owners)>1:
        relations.append({'kind':kind,'evidence':evidence,'invoices':sorted(owners)})


def components(scope):
    remaining = [set((invoice,)) for invoice in scope.invoices]
    for edge in scope.relations:
        owners = set(edge['invoices'])
        connected = [group for group in remaining if group & owners]
        remaining = [group for group in remaining if not group & owners] + [set().union(*connected)]
    return tuple(sorted(tuple(sorted(group)) for group in remaining))
