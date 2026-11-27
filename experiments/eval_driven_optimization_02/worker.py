"""Scoped read-only worker with timing for SQLite, Toolbox and injected wait."""
from contextvars import ContextVar
from multiprocessing import Pipe, Process
import os
from time import perf_counter_ns, sleep

from sqlalchemy import event
from sqlalchemy.orm import Session

from backend.agent.phase2_harness import ToolProcess
from backend.agent.tools import Toolbox, ToolInput
from backend.data.models import Task
from experiments.eval_driven_optimization_01.common import value_sha
from experiments.eval_driven_optimization_01.freeze import reader
from .scope import analyze

UNIT = ContextVar('edo2_unit')


def peak_working_set():
    if os.name!='nt':
        return None
    from ctypes import byref, c_size_t, POINTER, sizeof, Structure, WinDLL
    from ctypes.wintypes import BOOL, DWORD, HANDLE

    class Counters(Structure):
        _fields_ = [('cb',DWORD),('faults',DWORD),('peak',c_size_t),('current',c_size_t),
                    *((f'other{i}',c_size_t) for i in range(6))]

    kernel = WinDLL('kernel32')
    kernel.GetCurrentProcess.restype = HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = (HANDLE,POINTER(Counters),DWORD)
    kernel.K32GetProcessMemoryInfo.restype = BOOL
    counters = Counters()
    counters.cb = sizeof(counters)
    ok = kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(),byref(counters),sizeof(counters))
    return int(counters.peak) if ok else None


def read_worker(pipe, path, scenario, invoices, delay):
    begin = perf_counter_ns()
    engine = reader(path)
    clock = {'queries':0,'sql_ns':0}

    @event.listens_for(engine,'before_cursor_execute')
    def before(conn, cursor, statement, params, context, many):
        context.edo_started = perf_counter_ns()

    @event.listens_for(engine,'after_cursor_execute')
    def after(conn, cursor, statement, params, context, many):
        clock['queries']+=1
        clock['sql_ns']+=perf_counter_ns()-context.edo_started

    try:
        with Session(engine) as db:
            task = db.get(Task,scenario)
            full = analyze(db,task)
            if not set(invoices)<=set(full.invoices):
                raise PermissionError('UNAPPROVED_CHILD_SCOPE')
            # The scope descriptor never changes the frozen task row.
            sandbox = Task(id=task.id, invoice_ids=list(invoices), title=task.title,goal=task.goal)
            toolbox = Toolbox(db,sandbox)
            pipe.send({'ready':True,'child_begin':begin,'child_ready':perf_counter_ns()})
            while (request:=pipe.recv()) is not None:
                name,args,fault = request
                start = perf_counter_ns()
                previous = clock.copy()
                error = None
                out = None
                wait_start = perf_counter_ns()
                if delay:
                    sleep(delay)
                wait_end = perf_counter_ns()
                compute = perf_counter_ns()
                try:
                    if fault=='timeout':
                        sleep(12)
                    if fault=='transient':
                        raise ConnectionError
                    if fault=='conflict':
                        out = {'data':{'conflict':True},'evidence_refs':[]}
                    else:
                        checked = ToolInput.model_validate(args)
                        out = full.project(toolbox.call(name,args),checked.invoice_id)
                except Exception as exc:
                    error = ('SCOPE_DENIED' if isinstance(exc,PermissionError) else
                             'TRANSIENT' if isinstance(exc,ConnectionError) else
                             'INVALID_ARGUMENT' if isinstance(exc,ValueError) else 'TOOL_FAILURE')
                pipe.send({'output':out,'error':error,'queries':clock['queries']-previous['queries'],
                           'timing':{'worker_start_ns':start,'compute_start_ns':compute,
                                     'worker_end_ns':perf_counter_ns(),'wait_start_ns':wait_start,
                                     'wait_end_ns':wait_end,'sqlite_execute_ns':clock['sql_ns']-previous['sql_ns'],
                                     'child_peak_working_set_bytes':peak_working_set()}})
    except EOFError:
        pass
    finally:
        engine.dispose()
        pipe.close()


class ScopedProcess(ToolProcess):
    def __init__(self,path,scenario):
        super().__init__(path,scenario)
        self.unit = UNIT.get()
        self.lifecycle = None

    def start(self):
        self.pipe,child = Pipe()
        self.process = Process(target=read_worker,args=(child,self.path,self.scenario,self.unit.invoices,
                                                        self.unit.delay),daemon=True)
        self.lifecycle = perf_counter_ns()
        self.process.start()
        child.close()

    def close(self):
        super().close()
        if self.lifecycle is not None:
            self.unit.trace.record('worker_lifetime',self.unit.span_id,self.unit.role,self.unit.invoices,
                                   self.lifecycle,perf_counter_ns())
            self.lifecycle = None

    def call(self,name,args,timeout,fault=None):
        unit = self.unit
        with unit.trace.span('tool_call',unit.span_id,unit.role,(args['invoice_id'],)) as span:
            span['tool'] = name
            span['input_validated'] = True
            code = unit.budget.admit('tool')
            if code:
                span['error'] = code
                return {'output':None,'error':code,'queries':0}
            deadline = perf_counter_ns()+int(timeout*1e9)
            remaining = lambda: max(0,(min(deadline,unit.budget.deadline)-perf_counter_ns())/1e9)
            if self.process is None:
                with unit.trace.span('worker_start',span['id'],unit.role,unit.invoices) as boot:
                    self.start()
                    if not self.pipe.poll(remaining()):
                        self.close()
                        boot['error'] = span['error'] = 'TIMEOUT'
                        return {'output':None,'error':'TIMEOUT','queries':0}
                    ready = self.pipe.recv()
                    boot.update(ready)
            try:
                self.pipe.send((name,args,fault))
                span['dispatched'] = True
                if not self.pipe.poll(remaining()):
                    self.close()
                    span['error'] = 'TIMEOUT'
                    return {'output':None,'error':'TIMEOUT','queries':0}
                reply = self.pipe.recv()
            except (BrokenPipeError,EOFError,OSError):
                self.close()
                span['error'] = 'WORKER_LOST'
                return {'output':None,'error':'WORKER_LOST','queries':0}
            timing = reply.pop('timing')
            span.update(error=reply['error'],queries=reply['queries'],
                        evidence_ids=(reply['output'] or {}).get('evidence_refs',[]),
                        observation_sha256=None if not reply['output'] else value_sha(reply['output']))
            unit.trace.record('tool_compute',span['id'],unit.role,(args['invoice_id'],),
                              timing['compute_start_ns'],timing['worker_end_ns'],
                              {'sqlite_execute_ns':timing['sqlite_execute_ns'],
                               'child_peak_working_set_bytes':timing['child_peak_working_set_bytes']})
            if unit.delay:
                unit.trace.record('synthetic_io',span['id'],unit.role,(args['invoice_id'],),
                                  timing['wait_start_ns'],timing['wait_end_ns'])
            return reply
