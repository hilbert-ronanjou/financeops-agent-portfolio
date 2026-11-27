"""Only funded request entrypoint. Default construction has no live grant.

No key discovery, default endpoint access or environment-based authorization.
Provider-neutral ledger tests use in-memory Fake transport, never HTTP.
"""
import hashlib
import json
import time
from collections.abc import Callable
from decimal import Decimal
from dataclasses import dataclass
from backend.agent.billing import Ledger,canonical
from backend.agent import bailian_profile as bailian
from backend.agent import protocol_telemetry as telemetry

def measurement_summary(measurements,requests):
    """Unknown sent usage/fees must not be silently represented as measured zero."""
    unknown=any(r['state'] in ['SENT','PENDING'] for r in requests)
    settled=str(sum((Decimal(m['settled_cost']) for m in measurements),Decimal('0')))
    inputs=sum(m['usage']['prompt_tokens'] for m in measurements)
    outputs=sum(m['usage']['completion_tokens'] for m in measurements)
    return {'external_paid_calls':sum(bool(r['sent_at']) for r in requests),'actual_external_cost':None if unknown else settled,'settled_external_cost':settled,'real_model_tokens':{'input':None if unknown else inputs,'output':None if unknown else outputs,'known_input':inputs,'known_output':outputs},'provider_latency_ms':sum(m['provider_latency_ms'] for m in measurements) if measurements else None,'has_unresolved_provider_usage':unknown}

class ProviderFailure(RuntimeError):pass
class CancelledCall(RuntimeError):pass
class HttpFailure(ProviderFailure):
    def __init__(self, status):
        self.category = (
            'HTTP_AUTH_DENIED' if status in (401, 403) else
            'HTTP_RATE_OR_QUOTA_LIMIT' if status == 429 else
            'HTTP_PROVIDER_UNAVAILABLE' if status >= 500 else 'HTTP_REQUEST_REJECTED'
        )
        super().__init__(self.category)

@dataclass
class ControlledClient:
    ledger:Ledger
    grant_id:str
    transport:object
    before_request: Callable[[], None] | None = None

    def request(self,*,request_id,run_id,task_id,batch_id,model,payload,input_bound,output_limit):
        if self.before_request:
            self.before_request()
        g=self.ledger.grant(self.grant_id)
        if bool(getattr(self.transport,'simulation',False))!=g.simulation:raise PermissionError('SIMULATION_LIVE_GRANT_MISMATCH')
        is_bailian = g.provider == bailian.PROVIDER
        if is_bailian:
            bailian.validate_payload(payload, input_bound, output_limit)
        elif not g.simulation:
            # This reviewed text-only profile reserves the model's ENTIRE context
            # window, not a local token estimate. Unknown profiles fail closed.
            if model!='gpt-5.4-mini-2026-03-17' or input_bound!=400000 or g.max_input_tokens<400000:raise PermissionError('NO_VERIFIED_INPUT_UPPER_BOUND')
            if (g.pricing.input_per_million,g.pricing.cached_per_million,g.pricing.output_per_million,g.pricing.fixed_per_request)!=('0.75','0.075','4.50','0'):raise PermissionError('OFFICIAL_RATE_PROFILE_MISMATCH')
            if payload.get('service_tier')!='default' or payload.get('stream') is not False:raise PermissionError('UNSUPPORTED_BILLING_MODE')
        if payload.get('model')!=model or (not is_bailian and payload.get('max_completion_tokens')!=output_limit):raise PermissionError('PAYLOAD_LIMIT_MISMATCH')
        if not is_bailian and set(payload)-{'model','messages','tools','tool_choice','parallel_tool_calls','max_completion_tokens','stream','service_tier','reasoning_effort'}:raise PermissionError('UNSUPPORTED_PAYLOAD_FIELD')
        if any(not isinstance(m.get('content'),str) for m in payload.get('messages',[])):raise PermissionError('TEXT_ONLY_BILLING')
        if any(t.get('type')!='function' for t in payload.get('tools',[])):raise PermissionError('HOSTED_TOOLS_NOT_AUTHORIZED')
        fingerprint=hashlib.sha256(canonical(payload).encode()).hexdigest()
        reservation=self.ledger.reserve(request_id,self.grant_id,run_id,task_id,batch_id,g.provider,model,input_bound,output_limit,fingerprint)
        if reservation['state']!='RESERVED':raise PermissionError('REQUEST_ALREADY_SENT_OR_RESOLVED')
        self.ledger.mark_sent(request_id);start=time.perf_counter()
        telemetry.observe('HTTP_TRANSPORT')
        try:
            response=self.transport.send(payload,timeout=g.timeout_seconds,endpoint=g.endpoint)
        except BaseException as e:
            category=e.category if isinstance(e,HttpFailure) else 'TIMEOUT' if isinstance(e,TimeoutError) else 'CANCELLED' if isinstance(e,(CancelledCall,KeyboardInterrupt)) else 'RESPONSE_LOST' if isinstance(e,ConnectionError) else 'PROVIDER_ERROR'
            self.ledger.pending(request_id,category)
            telemetry.observe('PENDING')
            raise ProviderFailure(category) from None
        telemetry.observe('RESPONSE', response)
        if not isinstance(response,dict):
            self.ledger.pending(request_id,'PROVIDER_ERROR');telemetry.observe('PENDING');raise ProviderFailure('MALFORMED_PROVIDER_RESPONSE')
        if response.get('model')!=model:
            self.ledger.pending(request_id,'MODEL_MISMATCH');self.ledger.quarantine(self.grant_id);telemetry.observe('PENDING');raise ProviderFailure('MODEL_MISMATCH')
        telemetry.observe('RESPONSE_USAGE')
        if not response.get('usage'):
            self.ledger.pending(request_id,'USAGE_MISSING');telemetry.observe('PENDING');raise ProviderFailure('USAGE_MISSING')
        try:
            if not isinstance(response.get('id'),str) or not response['id']:raise ValueError('PROVIDER_REQUEST_ID_MISSING')
            usage=bailian.normalize_usage(response['usage']) if is_bailian else response['usage']
            cost=self.ledger.settle(request_id,usage,response['id'])
        except (ValueError,KeyError):
            self.ledger.pending(request_id,'USAGE_INVALID');self.ledger.quarantine(self.grant_id);telemetry.observe('PENDING');raise ProviderFailure('USAGE_INVALID') from None
        result = {'response':response,'measurement':{'request_id':request_id,'provider_request_id':response['id'],'returned_model':response['model'],'usage':response['usage'],'usage_source':'FAKE_PROVIDER' if g.simulation else 'PROVIDER','settled_cost':cost,'currency':g.pricing.currency,'provider_latency_ms':round((time.perf_counter()-start)*1000,3),'mode':'SIMULATED BILLING / NO REAL PROVIDER CALL' if g.simulation else 'REAL_LLM'}}
        telemetry.observe('SETTLED', result['measurement'])
        return result

class HttpTransport:
    simulation=False
    def __init__(self,credential_resolver,*,trust_env=True):
        self.credential_resolver=credential_resolver
        self.trust_env=trust_env
    def send(self,payload,timeout,endpoint):
        # No implicit retries/redirects. A new attempt MUST use a fresh reservation.
        import httpx
        secret=self.credential_resolver()
        if not secret:raise ProviderFailure('CREDENTIAL_UNAVAILABLE')
        try:
            with httpx.Client(timeout=timeout,follow_redirects=False,trust_env=self.trust_env) as client:
                response=client.post(endpoint,json=payload,headers={'Authorization':'Bearer '+secret})
                telemetry.observe('HTTP', response.status_code)
                if response.status_code!=200:raise HttpFailure(response.status_code)
                telemetry.observe('HTTP_JSON')
                data=response.json()
                telemetry.observe('OUTER_JSON')
                if secret in canonical(data):raise ProviderFailure('UNSAFE_PROVIDER_RESPONSE')
                return data
        except httpx.TimeoutException:raise TimeoutError() from None
        except httpx.RequestError:raise ConnectionError() from None

class ControlledToolModel:
    """Injected into the existing Harness; no copied planning or finance logic."""
    def __init__(self,client,run_id,task_id,batch_id,model,input_bound,output_limit):
        self.client,self.run_id,self.task_id,self.batch_id,self.model=client,run_id,task_id,batch_id,model
        self.input_bound,self.output_limit=input_bound,output_limit;self.measurements=[];self.sequence=0
        self.last_error=None
    def next_action(self,context):
        from backend.agent.model_runtime import TOOLS
        schemas=[{'type':'function','function':{'name':name,'description':'Read authorized simulated records or deterministic reconciliation.','parameters':{'type':'object','properties':{'invoice_id':{'type':'string'}},'required':['invoice_id'],'additionalProperties':False}}} for name in TOOLS]
        schemas.append({'type':'function','function':{'name':'finish_investigation','description':'Stop and leave every recommendation pending human review.','parameters':{'type':'object','properties':{},'additionalProperties':False}}})
        self.sequence+=1
        try:
            result=self.client.request(request_id=f'{self.run_id}:{self.sequence}',run_id=self.run_id,task_id=self.task_id,batch_id=self.batch_id,model=self.model,input_bound=self.input_bound,output_limit=self.output_limit,payload={'model':self.model,'messages':[{'role':'system','content':context['instructions']},{'role':'user','content':canonical(context)}],'tools':schemas,'tool_choice':'required','parallel_tool_calls':False,'max_completion_tokens':self.output_limit,'reasoning_effort':'none','stream':False,'service_tier':'default'})
        except PermissionError as e:
            self.last_error=str(e);raise
        except ProviderFailure as e:
            self.last_error=str(e);raise
        self.measurements.append(result['measurement'])
        message=result['response']['choices'][0]['message'];calls=message.get('tool_calls') or []
        if len(calls)!=1:raise ValueError('Exactly one controlled action per round required')
        call=calls[0]['function'];args=json.loads(call['arguments'])
        if call['name']=='finish_investigation':return {'stop':True,'note':message.get('content')}
        return {'tool':call['name'],'args':args,'note':message.get('content')}
