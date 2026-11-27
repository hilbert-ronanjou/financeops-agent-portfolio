"""Fixed local fixture generator. Scenario labels are never stored in source data."""
import random
from datetime import date, timedelta
from backend.data.models import Record, Task, Answer, Session, init_db
from backend.domain.rules import line_totals, dec, money

TITLES = ['正常全匹配','收货数量差异','采购价格差异','分次付款核对','付款后退款','疑似重复付款','供应商历史名称','关联证据不足','六张发票与干扰流水','混合付款状态']

def seed(db, scale=120):
    if db.query(Task).count(): return
    rng = random.Random(20261106)
    def put(id, scope, kind, data, parent=None):
        db.add(Record(id=id,scope=scope,kind=kind,parent_id=parent,data=data)); db.flush()
        return id
    put('ORG-001','global','company',{'name':'华辰智造科技有限公司（虚构）','simulated':True})
    for i in range(1,9):
        put(f'SUP-{i:03}','global','supplier',{'name':f'{["远川办公","南屿精密","云杉信息","合序机电","星桥设备","宏源工贸","启明技术","汇联服务"][i-1]}有限公司（模拟）','company_id':'ORG-001'},'ORG-001')
    sequence=0
    def chain(scope, index, scenario='normal'):
        nonlocal sequence
        sequence+=1
        base = f'HC26-{sequence:05}'
        sup = f'SUP-{rng.randint(1,8):03}'
        dt = str(date(2026,1,5)+timedelta(days=rng.randint(0,295)))
        qty, price, rate = '10', str(rng.randint(30,400)*10)+'.00', '0.13'
        po = put(base+'-PO',scope,'po',{'number':base+'-PO','supplier_id':sup,'date':dt,'lines':[{'sku':'配件-A','qty':qty,'price':price,'rate':rate,**line_totals(qty,price,rate)}]},sup)
        # Two receipts per PO demonstrate one-to-many document relationships.
        for n,q in enumerate(['4','4' if scenario=='quantity' else '6']):
            put(base+f'-GR{n}',scope,'receipt',{'po_id':po,'supplier_id':sup,'date':dt,'lines':[{'sku':'配件-A','qty':q}]},po)
        # Price-anomaly fixture deliberately exceeds the internal 1% PO tolerance.
        # Its amounts, tax, payments and private oracle all follow this unit price.
        iprice = str(money(dec(price)*dec('1.02'))) if scenario=='price' else price
        totals = line_totals(qty,iprice,rate)
        inv = base+'-INV'
        supplier_name = '云杉数码科技有限公司（模拟历史名称）' if scenario=='alias' else None
        put(inv,scope,'invoice',{'number':base+'-INV','po_id':None if scenario=='missing' else po,'supplier_id':None if scenario=='alias' else sup,'supplier_name':supplier_name,'date':dt,'lines':[{'sku':'配件-A','qty':qty,'price':iprice,'rate':rate,**totals}],**totals},None if scenario=='missing' else po)
        put(base+'-DOC',scope,'evidence',{'source':'模拟采购档案','summary':'采购、验收及发票存档；仅为模拟业务。','record_ids':[po,inv]},inv)
        if scenario=='alias':
            ev = put(base+'-NAME',scope,'evidence',{'source':'模拟供应商名称变更函','summary':'历史名称与当前供应商主体一致，档案已确认。','record_ids':[sup,inv]},sup)
            put(base+'-ALIAS',scope,'alias',{'name':supplier_name,'supplier_id':sup,'verified':True,'evidence_id':ev},sup)
        gross = dec(totals['gross'])
        amounts = [gross]
        if scenario=='split': amounts = [money(gross*dec('0.4')), gross-money(gross*dec('0.4'))]
        if scenario=='partial': amounts = [money(gross*dec('0.4'))]
        if scenario=='duplicate': amounts = [gross,gross]
        for n,amt in enumerate(amounts):
            pid = put(base+f'-PAY{n}',scope,'payment',{'supplier_id':sup,'amount':str(amt),'date':dt,'reference':base+'-TRANSFER' if scenario=='duplicate' else base+f'-TRANSFER{n}','invoice_hint':inv},sup)
            if scenario not in ['missing','uncertain']:
                put(base+f'-ALLOC{n}',scope,'allocation',{'payment_id':pid,'invoice_id':inv,'amount':str(amt),'confirmed':True},pid)
            put(base+f'-BANK{n}',scope,'bank',{'payment_id':pid,'amount':str(amt),'date':dt,'supplier_id':sup,'reference':base+f'-BANK{n}'},pid)
        if scenario=='refund':
            put(base+'-REF',scope,'refund',{'payment_id':base+'-PAY0','invoice_id':inv,'amount':str(money(gross*dec('0.2'))),'date':dt,'confirmed':True},base+'-PAY0')
        return inv
    patterns = [['normal'],['quantity'],['price'],['split'],['refund'],['duplicate'],['alias'],['missing'],['normal','split','partial','alias','uncertain','normal'],['normal','uncertain','partial']]
    for n,scenes in enumerate(patterns,1):
        scope = f'T{n:02}'
        ids = [chain(scope,i,s) for i,s in enumerate(scenes,1)]
        db.add(Task(id=scope,title=TITLES[n-1],goal='调查范围内全部发票，核对三单、净付款与证据；仅提交待审建议，证据不足则保留未知。',invoice_ids=ids))
        db.flush()
        expected={}
        for inv_id,scene in zip(ids,scenes):
            gross=dec(db.get(Record,inv_id).data['gross'])
            paid=money(gross*dec('0.4')) if scene=='partial' else gross*2 if scene=='duplicate' else dec('0') if scene in ['missing','uncertain'] else gross
            refund=money(gross*dec('0.2')) if scene=='refund' else dec('0')
            expected[inv_id]={'gross':str(money(gross)),'paid':str(money(paid)),'refunded':str(money(refund)),'net_paid':str(money(paid-refund)),'balance':str(money(gross-paid+refund)),'match_status':'FAIL' if scene in ['quantity','price'] else 'UNKNOWN' if scene=='missing' else 'PASS','payment_status':'PENDING' if scene in ['missing','uncertain','duplicate'] else 'PARTIAL' if scene in ['partial','refund'] else 'SETTLED','issues': ['QUANTITY_MISMATCH'] if scene=='quantity' else ['PRICE_MISMATCH'] if scene=='price' else ['DUPLICATE_CANDIDATE','OVERPAYMENT'] if scene=='duplicate' else [],'unknowns':['MISSING_PO','UNALLOCATED_PAYMENT'] if scene=='missing' else ['UNALLOCATED_PAYMENT'] if scene=='uncertain' else []}
        db.add(Answer(task_id=scope,data=expected))
        for j in range(4):
            put(f'{scope}-HIST-{j}',scope,'bank',{'amount':str(rng.randint(10,300)*100)+'.00','date':'2026-05-12','supplier_id':f'SUP-{rng.randint(1,8):03}','reference':f'历史转账-{j}','payment_id':None})
    for i in range(scale): chain('HISTORY',i,'normal')
    db.commit()

if __name__ == '__main__':
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('--scale',type=int,default=120); p.add_argument('--reset',action='store_true',help='重置全部调查、审核、评分；原始数据恢复为同一固定初始状态'); args=p.parse_args()
    if not 0<=args.scale<=5000: p.error('scale 必须为 0–5000')
    init_db()
    with Session() as db:
        seed(db,args.scale)
        if args.reset:
            from backend.api.app import reset_task
            for task in db.query(Task).all(): reset_task(db,task.id)
            db.commit()
