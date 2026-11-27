"""Persistent server-side monetary ledger; no credentials or finance DB access.

All tests use SIMULATED BILLING / NO REAL PROVIDER CALL. Positive live grants
are installed only by the local operator after separately recorded approval.
Agents have no grant-writing or ledger tools.
"""
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from decimal import Decimal,ROUND_CEILING
from pathlib import Path
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
from backend.data.models import now
from backend.agent import bailian_profile as bailian

UNIT=Decimal('0.000000000001')

def units(value):
    if isinstance(value,float):raise ValueError('Money must not be float')
    n=Decimal(value)
    if not n.is_finite() or n<0:raise ValueError('Invalid monetary value')
    return int((n/UNIT).to_integral_value(rounding=ROUND_CEILING))

def amount(value):return str(Decimal(value)*UNIT)

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)

BOUND_SCOPE = bailian.FORMAL_TASKS[9:]


def conservative_occupancy(rows, pricing):
    """Derive a second view of the same requests, without discounts or new funds."""
    costs = Counter()
    for row in rows:
        state = row['state']
        if state == 'SETTLED' and row['sent_at'] and row['response_id']:
            usage = validate_usage(json.loads(row['usage']))
            inputs, outputs = usage['prompt_tokens'], usage['completion_tokens']
            if inputs > row['input_tokens'] or outputs > row['output_tokens']:
                raise ValueError('USAGE_EXCEEDS_RESERVED_BOUND')
            cost = pricing.cost(inputs, outputs)
            if cost > row['reserved']:
                raise ValueError('FULL_PRICE_EXCEEDS_RESERVATION')
        elif state in ('RESERVED', 'SENT', 'PENDING'):
            cost = row['reserved']
        elif state == 'RELEASED' and not row['sent_at']:
            continue
        else:
            raise ValueError('INVALID_CONSERVATIVE_REQUEST_STATE')
        costs[row['task_id']] += cost
    return costs

class Pricing(BaseModel):
    model_config=ConfigDict(extra='forbid')
    currency:Literal['USD','CNY']
    input_per_million:str
    cached_per_million:str
    output_per_million:str
    fixed_per_request:str='0'
    source_url:str
    checked_date:str
    profile:Literal['text-chat-standard-v1','bailian-beijing-text-payg-v1']='text-chat-standard-v1'

    @model_validator(mode='after')
    def valid(self):
        for n in [self.input_per_million,self.cached_per_million,self.output_per_million,self.fixed_per_request]:units(n)
        if units(self.input_per_million)==0 or units(self.output_per_million)==0:raise ValueError('Missing price')
        if Decimal(self.cached_per_million)>Decimal(self.input_per_million):raise ValueError('Cache price exceeds input upper bound')
        if not self.source_url.startswith('https://'):raise ValueError('Official pricing reference required')
        return self

    def cost(self,inputs,outputs,cached=0):
        if min(inputs,outputs,cached)<0 or cached>inputs:raise ValueError('Invalid usage')
        return units(((Decimal(inputs-cached)*Decimal(self.input_per_million)+Decimal(cached)*Decimal(self.cached_per_million)+Decimal(outputs)*Decimal(self.output_per_million))/Decimal(1000000))+Decimal(self.fixed_per_request))

class Authorization(BaseModel):
    model_config=ConfigDict(extra='forbid')
    authorization_id:str=Field(min_length=3,max_length=100)
    status:Literal['PENDING','APPROVED']='PENDING'
    simulation:bool=True
    provider:str
    model:str
    endpoint:str
    batch_id:str
    allowed_tasks:list[str]=Field(min_length=1)
    approval_reference:str=''
    user_confirmed:bool=False
    billing_contract_verified:bool=False
    pricing:Pricing
    max_total:str
    max_task:str
    max_request:str
    max_requests:int=Field(gt=0,le=10000)
    max_task_requests:int=Field(gt=0,le=1000)
    max_input_tokens:int=Field(gt=0,le=1000000)
    max_output_tokens:int=Field(gt=0,le=100000)
    max_total_input:int=Field(gt=0)
    max_total_output:int=Field(gt=0)
    max_task_input:int=Field(gt=0)
    max_task_output:int=Field(gt=0)
    timeout_seconds:float=Field(gt=0,le=120,default=30)
    retries:int=Field(ge=0,le=1,default=0)

    @model_validator(mode='after')
    def valid(self):
        for n in [self.max_total,self.max_task,self.max_request]:units(n)
        if len(set(self.allowed_tasks))!=len(self.allowed_tasks):raise ValueError('Repeated task scope')
        if self.provider == bailian.PROVIDER:
            endpoint = bailian.endpoint_for(self.endpoint.removesuffix('/chat/completions'))
            prices = (self.pricing.input_per_million, self.pricing.cached_per_million,
                      self.pricing.output_per_million, self.pricing.fixed_per_request)
            if (self.endpoint != endpoint or self.model != bailian.MODEL
                    or self.batch_id != bailian.BATCH
                    or self.allowed_tasks != [bailian.PREFLIGHT, *bailian.FORMAL_TASKS]
                    or self.pricing.currency != 'CNY' or self.pricing.profile != bailian.PROFILE
                    or self.pricing.source_url != bailian.PRICE_URL or prices != bailian.RATES
                    or Decimal(self.max_total) > Decimal(bailian.BATCH_CAP)
                    or Decimal(self.max_task) > Decimal(bailian.TASK_CAP)
                    or Decimal(self.max_request) > Decimal(bailian.REQUEST_CAP)
                    or (self.max_input_tokens, self.max_output_tokens) != (bailian.INPUT_BOUND, bailian.OUTPUT_BOUND)
                    or self.max_task_requests > bailian.TASK_REQUESTS
                    or self.max_requests > len(self.allowed_tasks) * bailian.TASK_REQUESTS
                    or self.timeout_seconds > bailian.REQUEST_TIMEOUT or self.retries):
                raise ValueError('Unsupported Bailian billing contract')
        elif self.pricing.currency != 'USD' or (not self.simulation and (
                self.endpoint != 'https://api.openai.com/v1/chat/completions' or self.provider != 'openai')):
            raise ValueError('Unsupported live billing contract')
        return self

class Ledger:
    def __init__(self,path,*,account_bound=None):
        self.account_bound = account_bound
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connection() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY, config TEXT NOT NULL, hash TEXT NOT NULL, blocked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(id), run_id TEXT NOT NULL, task_id TEXT NOT NULL, batch_id TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL, reserved INTEGER NOT NULL, charged INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, usage TEXT, response_id TEXT, error TEXT, started_at TEXT NOT NULL, sent_at TEXT, ended_at TEXT);
            CREATE TABLE IF NOT EXISTS events(sequence INTEGER PRIMARY KEY, request_id TEXT, action TEXT NOT NULL, at TEXT NOT NULL);
            ''')

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path,timeout=15)) as c, c:
            c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=15000')
            yield c

    def install_by_operator(self,grant:Authorization):
        """No runtime API calls this method. Reinstallation cannot renew budget."""
        self.check(grant)
        data=canonical(grant.model_dump());sha=hashlib.sha256(data.encode()).hexdigest()
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');old=c.execute('SELECT hash FROM grants WHERE id=?',(grant.authorization_id,)).fetchone()
            if old:
                if old['hash']!=sha:raise PermissionError('IMMUTABLE_AUTHORIZATION')
                return
            if grant.provider == bailian.PROVIDER and not grant.simulation:
                if any(g['provider'] == bailian.PROVIDER and not g['simulation']
                       and g['batch_id'] == grant.batch_id
                       for g in (json.loads(row[0]) for row in c.execute('SELECT config FROM grants'))):
                    raise PermissionError('LIVE_BATCH_ALREADY_AUTHORIZED')
            c.execute('INSERT INTO grants(id,config,hash) VALUES (?,?,?)',(grant.authorization_id,data,sha))

    @staticmethod
    def check(g):
        if g.status!='APPROVED' or not g.user_confirmed or not g.approval_reference:raise PermissionError('USER_APPROVAL_REQUIRED')
        if not g.billing_contract_verified:raise PermissionError('UNVERIFIED_BILLING_CONTRACT')
        if min(units(g.max_total),units(g.max_task),units(g.max_request))<=0:raise PermissionError('ZERO_MONETARY_AUTHORIZATION')

    def grant(self,id):
        with self.connection() as c:row=c.execute('SELECT * FROM grants WHERE id=?',(id,)).fetchone()
        if not row or row['blocked']:raise PermissionError('NO_ACTIVE_AUTHORIZATION')
        g=Authorization.model_validate_json(row['config']);self.check(g);return g

    @staticmethod
    def enable_account_bound(conn, grant_id, receipt_digest):
        if grant_id != bailian.BATCH:
            raise PermissionError('ACCOUNT_BOUND_SCOPE_MISMATCH')
        conn.execute('''CREATE TABLE IF NOT EXISTS account_bound (
            grant_id TEXT PRIMARY KEY REFERENCES grants(id), receipt_digest TEXT NOT NULL)''')
        conn.execute('INSERT INTO account_bound VALUES (?,?)', (grant_id, receipt_digest))

    @staticmethod
    def bound_digest(conn, grant_id):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_bound'").fetchone():
            row = conn.execute('SELECT receipt_digest FROM account_bound WHERE grant_id=?', (grant_id,)).fetchone()
            return row[0] if row else None
        return None

    def check_account_bound(self, conn, grant_id, task_id):
        digest = self.bound_digest(conn, grant_id)
        guard = self.account_bound
        if digest is None and guard is None:
            return False
        if (grant_id != bailian.BATCH or task_id not in BOUND_SCOPE
                or digest is None or guard is None or guard.digest != digest):
            raise PermissionError('ACTIVE_ACCOUNT_BOUND_REQUIRED')
        grant = conn.execute('SELECT config, hash FROM grants WHERE id=?', (grant_id,)).fetchone()
        if grant['hash'] != guard.grant_digest or hashlib.sha256(grant['config'].encode()).hexdigest() != grant['hash']:
            raise PermissionError('ACCOUNT_BOUND_GRANT_CHANGED')
        guard.revalidate()
        return True

    def reserve(self,request_id,grant_id,run_id,task_id,batch_id,provider,model,input_bound,output_limit,fingerprint):
        if any(type(v) is not int or v<=0 for v in [input_bound,output_limit]):raise ValueError('TRUSTED_TOKEN_BOUND_REQUIRED')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');row=c.execute('SELECT * FROM grants WHERE id=?',(grant_id,)).fetchone()
            if not row or row['blocked']:raise PermissionError('NO_ACTIVE_AUTHORIZATION')
            g=Authorization.model_validate_json(row['config']);self.check(g)
            if (provider,model,batch_id)!=(g.provider,g.model,g.batch_id) or task_id not in g.allowed_tasks:raise PermissionError('AUTHORIZATION_SCOPE_MISMATCH')
            if input_bound>g.max_input_tokens or output_limit>g.max_output_tokens:raise PermissionError('REQUEST_TOKEN_LIMIT')
            bounded = self.check_account_bound(c, grant_id, task_id)
            if bounded and (input_bound, output_limit) != (bailian.INPUT_BOUND, bailian.OUTPUT_BOUND):
                raise PermissionError('NO_VERIFIED_TOKEN_BOUND')
            old=c.execute('SELECT * FROM requests WHERE id=?',(request_id,)).fetchone()
            if old:
                if (old['grant_id'],old['run_id'],old['task_id'],old['fingerprint'],old['input_tokens'],old['output_tokens'])!=(grant_id,run_id,task_id,fingerprint,input_bound,output_limit):raise PermissionError('IDEMPOTENCY_MISMATCH')
                return dict(old)
            cost=g.pricing.cost(input_bound,output_limit)
            if cost>units(g.max_request):raise PermissionError('REQUEST_MONEY_LIMIT')
            # BEGIN IMMEDIATE serializes check + reservation across threads/processes.
            rows=c.execute('SELECT * FROM requests WHERE grant_id=?',(grant_id,)).fetchall()
            if g.provider == bailian.PROVIDER and any(r['state'] in {'SENT', 'PENDING'} for r in rows):
                raise PermissionError('UNRESOLVED_PROVIDER_REQUEST')
            if bounded:
                full = conservative_occupancy(rows, g.pricing)
                if full[task_id] + cost > units(g.max_task):
                    raise PermissionError('CONSERVATIVE_TASK_BUDGET_EXHAUSTED')
                if sum(full.values()) + cost > min(units(g.max_total), units('30')):
                    raise PermissionError('CONSERVATIVE_BATCH_BUDGET_EXHAUSTED')
            task_requests = min(2, g.max_task_requests) if g.provider == bailian.PROVIDER and task_id == bailian.PREFLIGHT else g.max_task_requests
            for selected,money_limit,req_limit,in_limit,out_limit in [(rows,g.max_total,g.max_requests,g.max_total_input,g.max_total_output),([r for r in rows if r['task_id']==task_id],g.max_task,task_requests,g.max_task_input,g.max_task_output)]:
                used=sum(r['charged'] if r['state']=='SETTLED' else 0 if r['state']=='RELEASED' else r['reserved'] for r in selected)
                if used+cost>units(money_limit):raise PermissionError('MONETARY_BUDGET_EXHAUSTED')
                if len(selected)+1>req_limit:raise PermissionError('REQUEST_COUNT_EXHAUSTED')
                def token(r,field):
                    if r['state']=='RELEASED':return 0
                    if r['state']=='SETTLED':return json.loads(r['usage'])[field]
                    return r['input_tokens' if field=='prompt_tokens' else 'output_tokens']
                if sum(token(r,'prompt_tokens') for r in selected)+input_bound>in_limit or sum(token(r,'completion_tokens') for r in selected)+output_limit>out_limit:raise PermissionError('TOTAL_TOKEN_LIMIT')
            c.execute('INSERT INTO requests(id,grant_id,run_id,task_id,batch_id,fingerprint,state,reserved,input_tokens,output_tokens,started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',(request_id,grant_id,run_id,task_id,batch_id,fingerprint,'RESERVED',cost,input_bound,output_limit,now()))
            c.execute('INSERT INTO events(request_id,action,at) VALUES (?,?,?)',(request_id,'RESERVED',now()))
            return dict(c.execute('SELECT * FROM requests WHERE id=?',(request_id,)).fetchone())

    def mark_sent(self,id):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            request = c.execute('SELECT grant_id, task_id FROM requests WHERE id=?', (id,)).fetchone()
            if request:
                self.check_account_bound(c, request['grant_id'], request['task_id'])
            changed=c.execute("""UPDATE requests SET state='SENT',sent_at=? WHERE id=? AND state='RESERVED'
                                 AND grant_id IN (SELECT id FROM grants WHERE blocked=0)
                                 AND NOT EXISTS (
                                     SELECT 1 FROM requests r JOIN grants g ON g.id=r.grant_id
                                     WHERE r.grant_id=requests.grant_id AND r.state IN ('SENT','PENDING')
                                     AND json_extract(g.config, '$.provider')=?
                                 )""",(now(),id,bailian.PROVIDER)).rowcount
            if not changed:raise PermissionError('REQUEST_ALREADY_SENT_OR_RESOLVED')
            c.execute('INSERT INTO events(request_id,action,at) VALUES (?,?,?)',(id,'SENT',now()))

    def pending(self,id,category):
        # Store ONLY enumerated error classes; never raw provider exceptions.
        allowed={'TIMEOUT','CANCELLED','RESPONSE_LOST','PROVIDER_ERROR','USAGE_MISSING','USAGE_INVALID','MODEL_MISMATCH',
                 'HTTP_AUTH_DENIED','HTTP_RATE_OR_QUOTA_LIMIT','HTTP_PROVIDER_UNAVAILABLE','HTTP_REQUEST_REJECTED'}
        if category not in allowed:raise ValueError('Unknown error category')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE requests SET state='PENDING',error=?,ended_at=? WHERE id=? AND state IN ('SENT','PENDING')",(category,now(),id))
            c.execute("""UPDATE grants SET blocked=1 WHERE id IN
                         (SELECT grant_id FROM requests WHERE id=? AND state='PENDING')
                         AND json_extract(config, '$.provider')=?""", (id, bailian.PROVIDER))
            c.execute('INSERT INTO events(request_id,action,at) VALUES (?,?,?)',(id,'PENDING_'+category,now()))

    def release_unsent(self,id):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute("UPDATE requests SET state='RELEASED',ended_at=? WHERE id=? AND state='RESERVED'",(now(),id)).rowcount:raise PermissionError('SENT_RESERVATION_CANNOT_BE_RELEASED')
            c.execute('INSERT INTO events(request_id,action,at) VALUES (?,?,?)',(id,'RELEASED_UNSENT',now()))

    def settle(self,id,usage,response_id):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');r=c.execute('SELECT * FROM requests WHERE id=?',(id,)).fetchone()
            if not r or r['state'] not in ['SENT','PENDING','SETTLED']:raise PermissionError('INVALID_SETTLEMENT_STATE')
            normalized=validate_usage(usage)
            g=Authorization.model_validate_json(c.execute('SELECT config FROM grants WHERE id=?',(r['grant_id'],)).fetchone()[0])
            if normalized['prompt_tokens']>r['input_tokens'] or normalized['completion_tokens']>r['output_tokens']:raise ValueError('USAGE_EXCEEDS_RESERVED_BOUND')
            charge=g.pricing.cost(normalized['prompt_tokens'],normalized['completion_tokens'],normalized.get('prompt_tokens_details',{}).get('cached_tokens',0))
            if charge>r['reserved']:raise ValueError('COST_EXCEEDS_RESERVATION')
            if r['state']=='SETTLED':
                if r['usage']!=canonical(normalized) or r['response_id']!=response_id:raise PermissionError('CONFLICTING_SETTLEMENT')
                return amount(r['charged'])
            c.execute("UPDATE requests SET state='SETTLED',charged=?,usage=?,response_id=?,ended_at=? WHERE id=?",(charge,canonical(normalized),response_id,now(),id))
            c.execute('INSERT INTO events(request_id,action,at) VALUES (?,?,?)',(id,'SETTLED_PROVIDER_USAGE',now()))
            return amount(charge)

    def snapshot(self, grant_id=None):
        with self.connection() as c:
            scope = ' WHERE grant_id=?' if grant_id else ''
            args = (grant_id,) if grant_id else ()
            rows = [dict(r) for r in c.execute('SELECT * FROM requests' + scope + ' ORDER BY started_at,id', args)]
            currencies = {json.loads(row[0])['pricing']['currency'] for row in
                          c.execute('SELECT config FROM grants' + (' WHERE id=?' if grant_id else ''), args)}
        if len(currencies) > 1:
            raise ValueError('SPECIFY_GRANT_FOR_MIXED_CURRENCIES')
        return {'requests':rows,'settled_cost':amount(sum(r['charged'] for r in rows if r['state']=='SETTLED')),'pending_reservation':amount(sum(r['reserved'] for r in rows if r['state'] in ['SENT','PENDING','RESERVED'])),'currency':next(iter(currencies), 'USD'),'contains_credentials':False}

    def quarantine(self,grant_id):
        with self.connection() as c:c.execute('UPDATE grants SET blocked=1 WHERE id=?',(grant_id,))

def validate_usage(value):
    if not isinstance(value,dict):raise ValueError('USAGE_MISSING')
    allowed={'prompt_tokens','completion_tokens','total_tokens','prompt_tokens_details','completion_tokens_details'}
    if set(value)-allowed:raise ValueError('UNKNOWN_USAGE_CATEGORY')
    for k in ['prompt_tokens','completion_tokens','total_tokens']:
        if type(value.get(k)) is not int or value[k]<0:raise ValueError('INVALID_USAGE')
    if value['prompt_tokens']+value['completion_tokens']!=value['total_tokens']:raise ValueError('INVALID_USAGE_TOTAL')
    for key,known in [('prompt_tokens_details',{'cached_tokens'}),('completion_tokens_details',{'reasoning_tokens'})]:
        details=value.get(key) or {}
        if not isinstance(details,dict) or any(type(v) is not int or v<0 for v in details.values()):raise ValueError('INVALID_USAGE_DETAILS')
        # Unsupported audio/image/cache-write/prediction charges cannot silently
        # be priced as ordinary text. Explicit zeros are safe and common.
        if any(v!=0 for k,v in details.items() if k not in known):raise ValueError('UNSUPPORTED_BILLING_CATEGORY')
    if (value.get('prompt_tokens_details') or {}).get('cached_tokens',0)>value['prompt_tokens']:raise ValueError('INVALID_CACHED_USAGE')
    if (value.get('completion_tokens_details') or {}).get('reasoning_tokens',0)>value['completion_tokens']:raise ValueError('INVALID_REASONING_USAGE')
    return {**value,'prompt_tokens_details':value.get('prompt_tokens_details') or {},'completion_tokens_details':value.get('completion_tokens_details') or {}}
