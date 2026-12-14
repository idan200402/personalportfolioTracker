"""Deterministic draft resolution, validation, and non-blocking duplicate warnings."""
from datetime import datetime
from decimal import Decimal, localcontext

from models.extraction import ExtractionResult
from models.transaction import LOCAL_TZ, Transaction
from models.validation import validation_message
from services.portfolio import replay
from services.reinvestment import NOTE_PREFIX, local_day, matching_purchase


def _complete_trade_values(data, *, price_is_rounded):
    """Derive one missing trade value from source facts, without including fees."""
    values = {key: Decimal(data[key]) if data[key] is not None else None
              for key in ("quantity", "price", "total_value")}
    for key, value in values.items():
        if value is not None and (not value.is_finite() or value < 0 or (key == "quantity" and value == 0)):
            raise ValueError(f"{key} must be finite and {'positive' if key == 'quantity' else 'nonnegative'}")
    shares, price, gross = (values[key] for key in ("quantity", "price", "total_value"))
    with localcontext() as ctx:
        ctx.prec = 40
        if shares is None:
            if not price or price_is_rounded is True:
                raise ValueError("provide the actual share quantity; it cannot be derived from a zero or rounded price")
            data["quantity"] = str(gross / price)
            note = f"Share quantity derived from gross amount {gross} / unit price {price}."
        elif price is None:
            data["price"] = str(gross / shares)
            note = f"Unit price derived from gross amount {gross} / shares {shares}."
        elif gross is None:
            data["total_value"] = str(shares * price)
            note = ""
        else:
            note = ""
    if note:
        data["notes"] = "\n".join(filter(None, [data["notes"], note]))


def resolve_drafts(result: ExtractionResult, existing, source, original_input, *,
                   reinvest_dividends=True, dividend_price_lookup=None):
    transactions, issues, reinvestment_buys = [], [], set()
    def order(item):
        try:
            dt = datetime.fromisoformat(item[1].executed_at or "")
            timestamp = dt.replace(tzinfo=LOCAL_TZ).timestamp() if dt.tzinfo is None else dt.timestamp()
            return timestamp, 0 if item[1].type == "SPLIT" else 1
        except ValueError:
            return float("inf"), 1
    ordered = sorted(enumerate(result.transactions), key=order)
    for index, draft in ordered:
        prefix = f"Row {index + 1}" + (f" ({draft.ticker})" if draft.ticker else "")
        if draft.execution_status in ("pending", "cancelled", "rejected"):
            issues.append(f"{prefix}: {draft.execution_status} order excluded")
            continue
        if draft.execution_status != "executed":
            issues.append(f"{prefix}: confirm that the transaction was executed")
            continue
        data = draft.model_dump(exclude={"ticker_candidates", "quantity_mode", "execution_status", "price_is_rounded", "fees_cell_text", "cash_balance_after"})
        # Normalize again for pre-existing/session drafts and programmatic copies.
        data["fees"] = data["fees"] if data["fees"] and data["fees"].strip() else "0"
        data["currency"] = (data["currency"] or "USD").strip().upper() or "USD"
        for key in ("quantity", "price", "total_value"):
            if isinstance(data[key], str) and not data[key].strip():
                data[key] = None
        missing = [k for k in ("type", "executed_at") if data[k] is None]
        if draft.type != "FEE" and not draft.ticker:
            missing.append("ticker" + (f" ({', '.join(draft.ticker_candidates)})" if draft.ticker_candidates else ""))
        if draft.type in ("BUY", "SELL"):
            known = sum(data[k] is not None for k in ("price", "total_value"))
            known += data["quantity"] is not None or draft.quantity_mode == "all"
            if known < 2:
                missing.append("any two of quantity, price and gross total_value")
        elif draft.type in ("DIVIDEND", "FEE") and draft.total_value is None:
            missing.append("gross total_value")
        elif draft.type == "SPLIT" and draft.split_ratio is None:
            missing.append("split_ratio")
        if data["currency"] != "USD" and draft.fx_rate is None:
            missing.append("fx_rate (USD per transaction currency)")
        if missing:
            issues.append(f"{prefix}: please provide {', '.join(missing)}")
            continue
        try:
            executed = datetime.fromisoformat(data["executed_at"])
            if executed.tzinfo is None:
                executed = executed.replace(tzinfo=LOCAL_TZ)
            data["executed_at"] = executed
            data["fx_rate"] = draft.fx_rate or "1"
            if draft.quantity_mode == "all":
                if draft.type != "SELL":
                    raise ValueError("'all shares' is supported only for SELL")
                before = [t for t in existing + transactions if t.executed_at <= executed]
                state = replay(before)
                position = state.positions.get((draft.ticker or "").upper())
                if position is None or not position.quantity:
                    raise ValueError("no locally recorded shares are available at that date")
                data["quantity"] = str(position.quantity)
            if draft.type in ("BUY", "SELL"):
                _complete_trade_values(data, price_is_rounded=draft.price_is_rounded)
            if draft.type == "SPLIT":
                data["total_value"] = data["total_value"] or "0"
            for key in ("company_name", "exchange", "broker", "broker_reference", "notes"):
                data[key] = data[key] or ""
            if source == "screenshot" and draft.cash_balance_after is not None:
                fee, balance = Decimal(data["fees"]), Decimal(draft.cash_balance_after.replace(",", ""))
                if fee.is_finite() and balance.is_finite() and fee > 0 and fee == balance:
                    raise ValueError("the extracted fee equals the cash balance. Verify the fee column (second from the left); a blank fee cell means 0")
            if source == "screenshot" and draft.type in ("BUY", "SELL"):
                shares, price, gross = (Decimal(data[key]) for key in ("quantity", "price", "total_value"))
                if shares.is_finite() and price.is_finite() and gross.is_finite() and shares > 0 and price > 0 and gross >= 0:
                    difference = abs(gross - shares * price)
                    # Only reconcile discrepancies explained by the displayed price precision.
                    tolerance = shares * Decimal(1).scaleb(price.as_tuple().exponent) / 2 + Decimal("0.01")
                    rounded = draft.price_is_rounded is True or (draft.price_is_rounded is None and price.as_tuple().exponent <= -2)
                    if Decimal("0.01") < difference <= tolerance and rounded:
                        data["price"] = str(gross / shares)
                        note = f"Screenshot average price {price} was rounded; unit price derived from gross amount {gross} / shares {shares}."
                        data["notes"] = "\n".join(filter(None, [data["notes"], note]))
                    elif difference > Decimal("0.01"):
                        raise ValueError(f"Gross total mismatch: {shares} shares × {price} = {shares * price:,.2f}, but the source amount is {gross:,.2f} {data['currency']}. Please check the shares/amount or confirm that the displayed price is a rounded average.")
            separate = matching_purchase(draft, result.transactions, existing, reinvestment_buys) if source == "screenshot" and draft.type == "DIVIDEND" and reinvest_dividends else None
            if separate:
                key, buy, remainder = separate
                reinvestment_buys.add(key)
                data["quantity"], data["price"] = None, None
                lines = [line for line in data["notes"].splitlines() if not line.startswith(NOTE_PREFIX)]
                lines.append(f"{NOTE_PREFIX}{buy.quantity} {buy.ticker} shares on {local_day(buy.executed_at).isoformat()}; uninvested dividend remainder {remainder} {data['currency']}. No extra shares added on the dividend row.")
                data["notes"] = "\n".join(lines)
            if not separate and draft.type == "DIVIDEND" and (reinvest_dividends or data["quantity"] is not None or data["price"] is not None):
                net = Decimal(data["total_value"]) - Decimal(data["fees"])
                if not net.is_finite() or net <= 0:
                    raise ValueError("reinvested dividend income after fees must be positive")
                if data["quantity"] is None and data["price"] is None:
                    if dividend_price_lookup is None:
                        raise ValueError("provide reinvestment quantity or price for this dividend, or reply 'Estimate dividend shares using the closing price'. If the broker already lists a separate reinvestment BUY, say so to avoid counting its shares twice")
                    price, price_note = dividend_price_lookup(draft.ticker, executed.astimezone(LOCAL_TZ).date(), data["currency"])
                    data["price"] = str(price)
                    data["notes"] = "\n".join(filter(None, [data["notes"], price_note]))
                if data["quantity"] is None:
                    data["quantity"] = str(net / Decimal(data["price"]))
                elif data["price"] is None:
                    data["price"] = str(net / Decimal(data["quantity"]))
            tx = Transaction(**data, source=source, original_input=original_input)
            replay(existing + transactions + [tx])
            transactions.append(tx)
        except (ValueError, ArithmeticError) as exc:
            issues.append(f"{prefix}: {validation_message(exc)}")
    return transactions, issues


def duplicate_warnings(candidates, existing):
    warnings, seen = [], list(existing)
    for index, tx in enumerate(candidates):
        for old in seen:
            same_reference = bool(tx.broker_reference and old.broker_reference == tx.broker_reference and old.broker == tx.broker)
            # Date-level matching deliberately flags overlapping screenshot histories.
            same_trade = (tx.ticker == old.ticker and tx.type == old.type
                          and tx.executed_at.astimezone(LOCAL_TZ).date() == old.executed_at.astimezone(LOCAL_TZ).date()
                          and (tx.type == "DIVIDEND" or (tx.quantity == old.quantity and tx.price == old.price))
                          and tx.total_value == old.total_value and tx.currency == old.currency
                          and tx.split_ratio == old.split_ratio)
            if tx.id == old.id or same_reference or same_trade:
                warnings.append(f"Row {index + 1}: possible duplicate of {old.id} ({'same ID/reference' if tx.id == old.id or same_reference else 'same trade details/date'})")
        seen.append(tx)
    return warnings
