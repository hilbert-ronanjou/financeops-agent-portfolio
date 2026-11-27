"""Local trace with an explicit parent tree and leaf-only provider accounting."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from threading import Lock
from time import perf_counter_ns, time_ns
from uuid import uuid4


class Trace:
    def __init__(self, task):
        self.id, self.task = uuid4().hex, task
        self.spans = []
        self.lock = Lock()
        self.origin = perf_counter_ns()
        self.wall = time_ns()

    def utc(self, monotonic):
        return datetime.fromtimestamp((self.wall+monotonic-self.origin)/1e9,timezone.utc).isoformat()

    def record(self, name, parent, role, invoices, begin, end, data=None):
        assert end>=begin
        span = {'trace_id':self.id,'span_id':uuid4().hex,'parent_span_id':parent,'task_id':self.task,
                'invoice_ids':list(invoices),'role':role,'stage':name,'start_ns':begin,'end_ns':end,
                'start_utc':self.utc(begin),'end_utc':self.utc(end),'duration_ms':(end-begin)/1e6,
                **(data or {})}
        with self.lock:
            self.spans.append(span)
        return span

    @contextmanager
    def span(self, name, parent=None, role='coordinator', invoices=()):
        start = perf_counter_ns()
        data = {'id':uuid4().hex}
        try:
            yield data
        except BaseException as exc:
            data['exception_type'] = type(exc).__name__
            raise
        finally:
            self.record(name,parent,role,invoices,start,perf_counter_ns(),
                        {'span_id':data.pop('id'),**data})

    def totals(self):
        leaves = [span for span in self.spans if span['stage']=='model_request' and span.get('sent')]
        assert len({span['request_id'] for span in leaves})==len(leaves)
        settled = [span for span in leaves if span.get('fake_usage') is not None]
        return {'external_requests':0,'external_cost_cny':'0','supplier_tokens':None,
                'fake_requests':len(leaves),'pending_fake_requests':len(leaves)-len(settled),
                'fake_usage_tokens':sum(s['fake_usage']['total_tokens'] for s in settled),
                'fake_theoretical_cny':str(sum((Decimal(s['fake_theoretical_cny']) for s in settled),Decimal(0))),
                'request_bytes':sum(s['request_bytes'] for s in leaves),
                'proxy_tokens_bytes_div4':sum(s['request_bytes'] for s in leaves)/4}

    def validate(self):
        by = {s['span_id']:s for s in self.spans}
        assert len(by)==len(self.spans)
        assert sum(s['parent_span_id'] is None for s in self.spans)==1
        for span in self.spans:
            if span['parent_span_id']:
                parent = by[span['parent_span_id']]
                assert parent['start_ns'] <= span['start_ns'] <= span['end_ns'] <= parent['end_ns']
            if span['stage']!='model_request':
                assert 'fake_usage' not in span and 'fake_theoretical_cny' not in span
        return self.totals()
