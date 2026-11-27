from pydantic import BaseModel, ConfigDict, Field
from backend.data.models import Record
from backend.reconciliation.engine import encode, records, reconcile

class ToolInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    invoice_id: str = Field(min_length=1,max_length=100)

class ToolOutput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    data: dict | list
    evidence_refs: list[str]

class Toolbox:
    def __init__(self,db,task): self.db,self.task=db,task
    def call(self,name,args):
        a=ToolInput.model_validate(args)
        if a.invoice_id not in self.task.invoice_ids: raise PermissionError('工具请求超出任务作用域')
        inv=self.db.get(Record,a.invoice_id)
        if not inv or inv.kind!='invoice' or inv.scope!=self.task.id: raise PermissionError('单据作用域无效')
        po=inv.data.get('po_id')
        if name=='get_invoice': result=encode(inv)
        elif name=='get_purchase_order':
            r=self.db.get(Record,po) if po else None
            result=encode(r) if r else {'missing':True}
        elif name=='get_receipts': result=[encode(r) for r in records(self.db,inv.scope,'receipt') if r.data['po_id']==po]
        elif name in ['run_three_way_match','calculate_payment_balance']: result=reconcile(self.db,inv)
        elif name in ['get_payment_records','get_refund_records','search_bank_transactions','search_supplier_aliases','get_evidence']:
            kind={'get_payment_records':'payment','get_refund_records':'refund','search_bank_transactions':'bank','search_supplier_aliases':'alias','get_evidence':'evidence'}[name]
            result=[encode(r) for r in records(self.db,inv.scope,kind)]
        else: raise PermissionError('未注册工具；原始写入与最终审核不允许由 Agent 执行')
        refs=[r['id'] for r in result if 'id' in r] if isinstance(result,list) else result.get('evidence_refs',([result['id']] if 'id' in result else []))
        return ToolOutput(data=result,evidence_refs=refs).model_dump()
