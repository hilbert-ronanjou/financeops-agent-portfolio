"""FinanceOps has zero approved external paid calls. No credential inspection."""
from decimal import Decimal
from backend.agent.phase2_harness import Budget

def require_funded_call():
    # Env switches do not grant financial authorization. Kept as an explicit
    # fail-closed gate until a separately approved funded integration exists.
    if Budget().max_paid_requests==0:
        raise PermissionError('FINANCEOPS_PAID_CALL_LIMIT_ZERO')

def estimate_provider_cost(input_tokens,output_tokens,input_per_million=None,output_per_million=None):
    if input_per_million is None or output_per_million is None:return None
    return str((Decimal(input_tokens)*Decimal(input_per_million)+Decimal(output_tokens)*Decimal(output_per_million))/Decimal('1000000'))
