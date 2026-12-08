"""Match source BUY rows to dividends without inventing shares or spending cash twice."""
from datetime import datetime
from decimal import Decimal

from models.transaction import LOCAL_TZ

NOTE_PREFIX = "Dividend reinvestment recorded in separate BUY: "


def local_day(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    return (value.replace(tzinfo=LOCAL_TZ) if value.tzinfo is None else value).astimezone(LOCAL_TZ).date()


def matching_purchase(dividend, drafts, existing, used):
    """A unique same-stock buy within 7 days, using net income to fractional precision.

    At most 0.10 currency unit can remain uninvested, and the remainder must also
    fit the smallest displayed share increment. Unrelated/larger buys do not match.
    """
    matches = []
    day = local_day(dividend.executed_at)
    net = Decimal(dividend.total_value) - Decimal(dividend.fees or "0")
    candidates = [(('draft', i), item) for i, item in enumerate(drafts)]
    candidates += [(('existing', item.id), item) for item in existing]
    for key, buy in candidates:
        if key in used or buy.type != "BUY" or getattr(buy, "execution_status", "executed") != "executed":
            continue
        if (buy.ticker or "").upper() != (dividend.ticker or "").upper():
            continue
        if (buy.currency or "USD").upper() != (dividend.currency or "USD").upper():
            continue
        if buy.broker and dividend.broker and buy.broker.casefold() != dividend.broker.casefold():
            continue
        try:
            if not 0 <= (local_day(buy.executed_at) - day).days <= 7:
                continue
            quantity, price, fees = Decimal(buy.quantity), Decimal(buy.price), Decimal(buy.fees or "0")
            gross = Decimal(buy.total_value) if buy.total_value is not None else quantity * price
            if not all(value.is_finite() for value in (quantity, price, fees, gross, net)):
                continue
            if quantity <= 0 or price <= 0 or gross <= 0 or fees < 0:
                continue
            if abs(gross - quantity * price) > quantity * Decimal(1).scaleb(price.as_tuple().exponent) / 2 + Decimal("0.01"):
                continue
            remainder = net - gross - fees
            allowance = min(price * Decimal(1).scaleb(quantity.as_tuple().exponent) + Decimal("0.01"), Decimal("0.10"))
            if Decimal(0) <= remainder <= allowance:
                matches.append((key, buy, remainder))
        except (ValueError, ArithmeticError, TypeError):
            continue
    if len(matches) > 1:
        raise ValueError("multiple BUY rows could be this dividend's reinvestment; identify the correct purchase in chat before adding more shares")
    return matches[0] if matches else None
