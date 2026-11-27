from decimal import Decimal, ROUND_HALF_UP
from dataclasses import dataclass

def dec(value):
    if isinstance(value, float):
        raise ValueError('财务金额禁止 float 输入')
    return Decimal(str(value))

def money(value):
    return dec(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

def line_totals(qty, price, rate):
    net = money(dec(qty) * dec(price))
    tax = money(net * dec(rate))
    return {'net': str(net), 'tax': str(tax), 'gross': str(net + tax)}

@dataclass(frozen=True)
class Tolerances:
    amount: Decimal = Decimal('0.01')
    quantity: Decimal = Decimal('0')
    price_relative: Decimal = Decimal('0.01')
    duplicate_days: int = 3

TOLERANCES = Tolerances()

def price_outside_tolerance(invoice_price, order_price, tolerances=TOLERANCES):
    """Internal procurement policy, not a tax rule; inclusive ±1% of PO price.

    Compare without division or cent rounding. A zero PO price only permits zero.
    """
    actual, reference = dec(invoice_price), dec(order_price)
    if reference == 0:
        return actual != 0
    return abs(actual - reference) > abs(reference) * tolerances.price_relative

REVIEW_STATES = {'APPROVED', 'REJECTED', 'NEEDS_MATERIAL'}
