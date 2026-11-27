"""Self-contained E6 exercise with a new synthetic source and hard-blocked network."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.agent.billing import Ledger
from backend.data.models import Record, Task
from experiments.eval_driven_optimization_01.freeze import NORMAL, seed_case
from experiments.eval_driven_optimization_02 import runtime
from experiments.v2_final_admission.fanin import audit

from .adapter import ScheduledModel


def actor(payload):
    messages = payload['messages']
    plan = json.loads(messages[1]['content'])['task_schedule']
    target = plan['current_invoice']
    seen = [json.loads(item['content']) for item in messages[3::2]]
    if not target:
        return runtime.FINISH
    tools = {row['tool'] for row in seen if not row['error'] and row['args']['invoice_id']==target}
    method = 'run_three_way_match' if 'get_invoice' in tools else 'get_invoice'
    return method,{'invoice_id':target}


def main():
    scenario = 'E6-PUBLIC-SYNTHETIC'
    binding = scenario+':demo'
    transport = runtime.MeteredTransport
    with TemporaryDirectory(prefix='e6-demo-',dir=Path.cwd()) as folder, ExitStack() as stack:
        source = Path(folder)/'sources.db'
        engine = create_engine('sqlite:///'+source.as_posix())
        Record.__table__.create(engine)
        Task.__table__.create(engine)
        with Session(engine) as db:
            seed_case(db,scenario,(NORMAL,NORMAL),373)
            db.commit()
        engine.dispose()
        offline = stack.enter_context(runtime.offline([binding]))
        stack.enter_context(patch.object(runtime,'Model',ScheduledModel))
        stack.enter_context(patch.object(runtime,'MeteredTransport',
                                          lambda _,m,i:transport(actor,m,i)))
        ledger = Ledger(Path(folder)/'simulator.db')
        runtime.grant_for(ledger)
        case = runtime.execute(source,scenario,ledger,binding,workers=1,split=False,
                               strategy='full',relations=True,on_result=audit)
        result = case['run']
        assert result['execution_status']=='COMPLETED_PENDING_REVIEW' and case['review']['code']=='PASS'
        assert len(result['confirmed_facts'])==2 and len(offline)==5
        assert case['totals']['external_requests']==0
        print(json.dumps({'mode':'OFFLINE_FIXED_RULE_ACTOR','invoices':len(result['confirmed_facts']),
                          'status':result['execution_status'],'fake_model_requests':len(offline),
                          'dispatched':len(result['tool_history']),'external_requests':0,'external_cny':'0'}))


if __name__=='__main__':
    main()
