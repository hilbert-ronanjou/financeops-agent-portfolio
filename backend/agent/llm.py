"""Optional compatible tool-calling adapter; not enabled or validated in Phase 1.
The runtime's offline planner never imports secrets or invokes this adapter.
"""
import os
import httpx
from typing import Protocol

class Model(Protocol):
    def next_action(self,messages:list,tools:list)->dict: ...

class CompatibleModel:
    def next_action(self,messages,tools):
        from backend.agent.phase2_safety import require_funded_call
        require_funded_call()
        if os.getenv('FINANCEOPS_LLM_ENABLED')!='true': raise RuntimeError('LLM explicitly disabled')
        url=os.environ['FINANCEOPS_LLM_URL']
        if not url.startswith('https://'): raise ValueError('模型服务必须使用 HTTPS')
        with httpx.Client(timeout=45,follow_redirects=False) as client:
            r=client.post(url,headers={'Authorization':'Bearer '+os.environ['FINANCEOPS_LLM_KEY']},json={'model':os.environ['FINANCEOPS_LLM_MODEL'],'messages':messages,'tools':tools})
            r.raise_for_status(); return r.json()
