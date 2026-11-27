"""One bounded, free engineering batch. No external model path."""
import argparse
import json
import hashlib
from pathlib import Path
from datetime import datetime,timezone
from dataclasses import asdict
from backend.agent.phase2_harness import VARIANTS,Budget
from backend.evaluation.phase2_data import ROOT,generate_dataset,verify_dataset
from backend.evaluation.phase2_runner import run_one,export_experiment,get_runs

def main():
    p=argparse.ArgumentParser();p.add_argument('--stage',choices=['generate','verify','all'],default='all');p.add_argument('--variant',choices=list(VARIANTS));p.add_argument('--root',type=Path,default=ROOT);args=p.parse_args()
    if args.stage=='verify':print(json.dumps(verify_dataset(args.root),ensure_ascii=False));return
    manifest=generate_dataset(args.root)
    print('Dataset frozen:',manifest['dataset_hash'],flush=True)
    if args.stage=='generate':return
    batch='batch-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f');log=[];variants=[args.variant] if args.variant else list(VARIANTS)
    def run_set(split,experiment,recovery=True,fault=None,scenarios=None):
        specs=manifest['splits'][split]['scenarios']
        for spec in specs:
            if scenarios and spec['scenario_id'] not in scenarios:continue
            for variant in variants:
                r=run_one(split,spec['scenario_id'],variant,experiment,args.root,recovery=recovery,fault=fault)
                line={'run_id':r['run_id'],'experiment':experiment,'scenario':spec['scenario_id'],'variant':variant,'status':r['execution_status'],'correct':r['assessment']['fully_correct']};log.append(line);print(json.dumps(line),flush=True)
        return export_experiment(experiment,args.root)
    # First natural dev pass. No holdout outcomes inspected for optimization.
    run_set('dev',batch+'-dev')
    # Bounded, explicitly injected failure if natural set has no representative
    # recovery failures. First measure with recovery OFF, then enable ONLY retry.
    experiment=batch+'-recovery'
    scenario=manifest['splits']['dev']['scenarios'][0]['scenario_id']
    before=run_one('dev',scenario,'V1',experiment,args.root,recovery=False,fault={'tool':'get_invoice','type':'transient'})
    (args.root/(experiment+'-hypothesis.json')).write_text(json.dumps({'observed_before_run':before['run_id'],'observed_failure':before['termination_reason'],'hypothesis':'仅启用一次受控只读临时错误重试，有望恢复工具调查；不改模型、数据、Prompt、评分器或其他预算。','changed_variable':'recovery_enabled','held_constant':['model','context full','data','tools','scorer','budget','single transient fault seed'],'injected':True},ensure_ascii=False,indent=2),encoding='utf8')
    after=run_one('dev',scenario,'V1',experiment,args.root,recovery=True,fault={'tool':'get_invoice','type':'transient'})
    export_experiment(experiment,args.root)
    # Freeze code/config AFTER the bounded experiment, BEFORE first holdout run.
    files=['backend/agent/phase2_harness.py','backend/agent/phase2_context.py','backend/evaluation/phase2_runner.py','backend/evaluation/phase2_data.py','backend/reconciliation/engine.py','backend/domain/rules.py','backend/agent/tools.py']
    freeze={'created_at':datetime.now(timezone.utc).isoformat(),'dataset_hash':manifest['dataset_hash'],'files':{f:hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in files},'budget':asdict(Budget()),'model':'feedback-mock-1','variants':VARIANTS,'optimization_before':before['run_id'],'optimization_after':after['run_id']}
    (args.root/(batch+'-implementation-freeze.json')).write_text(json.dumps(freeze,ensure_ascii=False,indent=2),encoding='utf8')
    run_set('holdout',batch+'-holdout')
    verify_dataset(args.root)
    for f,h in freeze['files'].items():assert hashlib.sha256(Path(f).read_bytes()).hexdigest()==h
    report={'batch_id':batch,'dataset_hash':manifest['dataset_hash'],'dev_experiment':batch+'-dev','holdout_experiment':batch+'-holdout','optimization_experiment':experiment,'optimization':{'before_run':before['run_id'],'after_run':after['run_id'],'before_correct':before['assessment']['fully_correct'],'after_correct':after['assessment']['fully_correct']},'external_paid_calls':0,'actual_external_cost':'0.00','real_model_status':'NOT_TESTED_BUDGET_ZERO','completed_at':datetime.now(timezone.utc).isoformat()}
    (args.root/(batch+'-log.json')).write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding='utf8')
    (args.root/'latest-batch.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('Completed:',batch,flush=True)

if __name__=='__main__':main()
