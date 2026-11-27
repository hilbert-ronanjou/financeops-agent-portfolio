from datetime import date
from backend.data.models import Record
from backend.domain.rules import dec, money, line_totals, price_outside_tolerance, TOLERANCES as T

def records(db, scope, kind):
    # Source records are immutable. Cache only for the lifetime of this request /
    # unit of work, avoiding repeated SQL queries during full-ledger summaries.
    cache=db.info.setdefault('source_scope_cache',{})
    if scope not in cache:
        rows=db.query(Record).filter_by(scope=scope).order_by(Record.id).all()
        cache[scope]={k:[r for r in rows if r.kind==k] for k in {r.kind for r in rows}}
    return cache[scope].get(kind,[])

def encode(r):
    return {'id':r.id,'kind':r.kind,**r.data}

def reconcile(db, invoice):
    d, scope = invoice.data, invoice.scope
    refs = [invoice.id]
    issues, unknown = [], []
    po = db.get(Record,d.get('po_id')) if d.get('po_id') else None
    receipts = records(db,scope,'receipt')
    supplier = d.get('supplier_id')
    if not supplier:
        aliases = [a for a in records(db,scope,'alias') if a.data['name']==d.get('supplier_name') and a.data['verified'] and db.get(Record,a.data['evidence_id'])]
        if aliases:
            supplier = aliases[0].data['supplier_id']; refs += [aliases[0].id,aliases[0].data['evidence_id']]
        else: unknown.append('SUPPLIER_UNCONFIRMED')
    if not po: unknown.append('MISSING_PO')
    else:
        refs.append(po.id)
        if supplier and supplier != po.data['supplier_id']: issues.append('SUPPLIER_MISMATCH')
        gr = [r for r in receipts if r.data['po_id']==po.id]
        refs += [r.id for r in gr]
        if not gr: unknown.append('MISSING_RECEIPT')
        if any(r.data['supplier_id']!=po.data['supplier_id'] for r in gr): issues.append('RECEIPT_SUPPLIER_MISMATCH')
        for line in d['lines']:
            pl = next((l for l in po.data['lines'] if l['sku']==line['sku']),None)
            if not pl: unknown.append('MISSING_PO_LINE'); continue
            received = sum((dec(l['qty']) for r in gr for l in r.data['lines'] if l['sku']==line['sku']),dec('0'))
            invoiced = sum((dec(l['qty']) for inv in records(db,scope,'invoice') if inv.data.get('po_id')==po.id for l in inv.data['lines'] if l['sku']==line['sku']),dec('0'))
            if gr and invoiced > received+T.quantity: issues.append('QUANTITY_MISMATCH')
            if price_outside_tolerance(line['price'], pl['price']): issues.append('PRICE_MISMATCH')
    for line in d['lines']:
        computed = line_totals(line['qty'],line['price'],line['rate'])
        if any(abs(dec(line[k])-dec(computed[k]))>T.amount for k in computed): issues.append('ARITHMETIC_MISMATCH')
    for k in ['net','tax','gross']:
        if abs(sum((dec(l[k]) for l in d['lines']),dec('0'))-dec(d[k]))>T.amount: issues.append('ARITHMETIC_MISMATCH')
    allocations = [a for a in records(db,scope,'allocation') if a.data['invoice_id']==invoice.id and a.data['confirmed']]
    refs += [a.id for a in allocations]
    pays = {p.id:p for p in records(db,scope,'payment')}
    paid=dec('0')
    for a in allocations:
        p=pays.get(a.data['payment_id'])
        if not p or p.data['supplier_id']!=supplier:
            unknown.append('INVALID_ALLOCATION'); continue
        allocated=sum((dec(x.data['amount']) for x in records(db,scope,'allocation') if x.data['payment_id']==p.id and x.data['confirmed']),dec('0'))
        if allocated>dec(p.data['amount'])+T.amount:
            unknown.append('OVER_ALLOCATION'); continue
        paid+=dec(a.data['amount']); refs.append(p.id)
    refunds=[r for r in records(db,scope,'refund') if r.data['invoice_id']==invoice.id and r.data['confirmed']]
    refunded=sum((dec(r.data['amount']) for r in refunds),dec('0')); refs += [r.id for r in refunds]
    net=money(paid-refunded); due=dec(d['gross']); balance=money(due-net)
    unresolved=[p for p in pays.values() if p.data.get('invoice_hint')==invoice.id and not any(a.data['payment_id']==p.id for a in records(db,scope,'allocation') if a.data['confirmed'])]
    if unresolved: unknown.append('UNALLOCATED_PAYMENT'); refs += [p.id for p in unresolved]
    candidates=[]
    linked=[pays[a.data['payment_id']] for a in allocations if a.data['payment_id'] in pays]
    for i,p in enumerate(linked):
        for q in linked[i+1:]:
            if p.data['supplier_id']==q.data['supplier_id'] and dec(p.data['amount'])==dec(q.data['amount']) and abs((date.fromisoformat(p.data['date'])-date.fromisoformat(q.data['date'])).days)<=T.duplicate_days:
                candidates.append({'payment_ids':[p.id,q.id],'same_reference':p.data['reference']==q.data['reference'],'status':'CANDIDATE_REQUIRES_HUMAN'})
    if candidates: issues.append('DUPLICATE_CANDIDATE')
    if net>due+T.amount: issues.append('OVERPAYMENT')
    payment='PENDING' if unresolved or any(x in unknown for x in ['INVALID_ALLOCATION','OVER_ALLOCATION']) or net>due+T.amount else 'UNPAID' if net<=0 else 'SETTLED' if abs(balance)<=T.amount else 'PARTIAL'
    match='FAIL' if any(x not in ['DUPLICATE_CANDIDATE','OVERPAYMENT'] for x in issues) else 'UNKNOWN' if any(x not in ['UNALLOCATED_PAYMENT'] for x in unknown) else 'PASS'
    return {'invoice_id':invoice.id,'date':d['date'],'gross':d['gross'],'paid':str(money(paid)),'refunded':str(money(refunded)),'net_paid':str(net),'balance':str(balance),'payment_status':payment,'match_status':match,'review_status':'PENDING_REVIEW','issues':sorted(set(issues)),'unknowns':sorted(set(unknown)),'duplicate_candidates':candidates,'evidence_refs':sorted(set(refs))}
