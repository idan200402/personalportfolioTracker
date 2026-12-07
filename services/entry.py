"""Deterministic draft resolution, validation, and non-blocking duplicate warnings."""
from datetime import datetime
from decimal import Decimal

from models.extraction import ExtractionResult
from models.transaction import LOCAL_TZ, Transaction
from services.portfolio import replay


def resolve_drafts(result: ExtractionResult, existing, source, original_input):
    transactions, issues = [], []
    def order(item):
        try:
            dt = datetime.fromisoformat(item[1].executed_at or "")
            timestamp = dt.replace(tzinfo=LOCAL_TZ).timestamp() if dt.tzinfo is None else dt.timestamp()
            return timestamp, 0 if item[1].type == "SPLIT" else 1
        except ValueError:
            return float("inf"), 1
    ordered = sorted(enumerate(result.transactions), key=order)
    for index, draft in ordered:
        prefix = f"Row {index + 1}"
        if draft.execution_status in ("pending", "cancelled", "rejected"):
            issues.append(f"{prefix}: {draft.execution_status} order excluded")
            continue
        if draft.execution_status != "executed":
            issues.append(f"{prefix}: confirm that the transaction was executed")
            continue
        data = draft.model_dump(exclude={"ticker_candidates", "quantity_mode", "execution_status"})
        missing = [k for k in ("type", "executed_at", "fees", "currency") if data[k] is None]
        if draft.type != "FEE" and not draft.ticker:
            missing.append("ticker" + (f" ({', '.join(draft.ticker_candidates)})" if draft.ticker_candidates else ""))
        if draft.type in ("BUY", "SELL"):
            missing += [k for k in ("price",) if data[k] is None]
            if draft.quantity_mode != "all" and draft.quantity is None:
                missing.append("quantity")
        elif draft.type in ("DIVIDEND", "FEE") and draft.total_value is None:
            missing.append("gross total_value")
        elif draft.type == "SPLIT" and draft.split_ratio is None:
            missing.append("split_ratio")
        if draft.currency and draft.currency != "USD" and draft.fx_rate is None:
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
            if draft.type in ("BUY", "SELL") and data["total_value"] is None:
                data["total_value"] = str(Decimal(data["quantity"]) * Decimal(data["price"]))
            if draft.type == "SPLIT":
                data["total_value"] = data["total_value"] or "0"
            for key in ("company_name", "exchange", "broker", "broker_reference", "notes"):
                data[key] = data[key] or ""
            tx = Transaction(**data, source=source, original_input=original_input)
            replay(existing + transactions + [tx])
            transactions.append(tx)
        except (ValueError, ArithmeticError) as exc:
            issues.append(f"{prefix}: {exc}")
    return transactions, issues


def duplicate_warnings(candidates, existing):
    warnings, seen = [], list(existing)
    for index, tx in enumerate(candidates):
        for old in seen:
            same_reference = bool(tx.broker_reference and old.broker_reference == tx.broker_reference and old.broker == tx.broker)
            # Date-level matching deliberately flags overlapping screenshot histories.
            same_trade = (tx.ticker == old.ticker and tx.type == old.type
                          and tx.executed_at.astimezone(LOCAL_TZ).date() == old.executed_at.astimezone(LOCAL_TZ).date()
                          and tx.quantity == old.quantity and tx.price == old.price
                          and tx.total_value == old.total_value and tx.currency == old.currency
                          and tx.split_ratio == old.split_ratio)
            if tx.id == old.id or same_reference or same_trade:
                warnings.append(f"Row {index + 1}: possible duplicate of {old.id} ({'same ID/reference' if tx.id == old.id or same_reference else 'same trade details/date'})")
        seen.append(tx)
    return warnings
