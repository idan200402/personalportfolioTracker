from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pandas as pd
import streamlit as st

from models.transaction import LOCAL_TZ, Transaction
from models.validation import validation_message
from services.entry import duplicate_warnings

EDIT_FIELDS = ["ticker", "company_name", "exchange", "type", "executed_at", "time_precision",
               "quantity", "price", "total_value", "fees", "currency", "fx_rate", "split_ratio",
               "broker", "broker_reference", "notes"]


def context():
    return st.session_state.context


def money(value):
    return "Unavailable" if value is None else f"${value:,.2f}"


def display_frame(rows):
    return pd.DataFrame([{k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()} for row in rows])


def stage(transactions, label="Review transactions", *, origin=None):
    st.session_state.pending = dict(token=str(uuid4()), rows=[t.model_dump(mode="json") for t in transactions], label=label, origin=origin)


def clear_market():
    st.session_state.pop("market_fingerprint", None)


def preview():
    pending = st.session_state.get("pending")
    if not pending:
        return
    st.subheader(pending["label"])
    st.caption("Edit decimal values as text to preserve precision. Gross total excludes fees. DIVIDEND rows with quantity and price reinvest the amount after fees in the same stock. Uncheck Keep to remove a row. Nothing is saved until confirmation.")
    rows = [{"Keep": True, **{k: row.get(k) or "" for k in EDIT_FIELDS}} for row in pending["rows"]]
    edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
        column_config={"Keep": st.column_config.CheckboxColumn(), "type": st.column_config.SelectboxColumn(options=["BUY", "SELL", "DIVIDEND", "SPLIT", "FEE"])},
        key="preview_" + pending["token"])
    for row in pending["rows"]:
        if row["type"] == "DIVIDEND" and "ESTIMATED dividend reinvestment" in row.get("notes", ""):
            st.warning(row["notes"])
    txs, errors, current_rows = [], [], []
    for index, row in enumerate(edited.to_dict("records")):
        if not row.pop("Keep"):
            continue
        try:
            data = {**pending["rows"][index], **row}
            current_rows.append(data)
            for field in ("ticker", "quantity", "price", "split_ratio"):
                if data[field] == "":
                    data[field] = None
            txs.append(Transaction.model_validate(data))
        except ValueError as exc:
            errors.append(f"Row {index + 1}: {validation_message(exc)}")
    repo, market = context()["repo"], context()["market"]
    duplicates = duplicate_warnings(txs, repo.list_transactions())
    for error in errors:
        st.error(error)
    for warning in duplicates:
        st.warning(warning)
    duplicate_ok = st.checkbox("I reviewed the possible duplicates and want to keep these trades", key="dup_" + pending["token"]) if duplicates else True
    confirm = st.checkbox("I confirm these executed transactions, execution prices, quantities, fees, currency and dates", key="confirm_" + pending["token"])
    left, right = st.columns(2)
    if left.button("Confirm and save", type="primary", disabled=bool(errors) or not txs or not confirm or not duplicate_ok):
        try:
            # Market validation and the complete deterministic ledger check are required.
            for ticker in sorted({t.ticker for t in txs if t.ticker}):
                market.validate_ticker(ticker)
            repo.insert_batch(txs, pending["token"])
            st.session_state.pop("pending", None)
            st.session_state.pop("ai_draft", None)
            if pending.get("origin") == "ai":
                messages = st.session_state.setdefault("ai_messages", [])
                messages.append({"role": "assistant", "content": f"Saved {len(txs)} transaction(s). This batch is complete; your next message starts a new batch."})
                st.session_state.ai_context_start = len(messages)
                for key in ("ai_original", "ai_source", "ai_images", "ai_issues", "ai_validated_settings"):
                    st.session_state.pop(key, None)
                st.session_state.ai_upload_version = st.session_state.get("ai_upload_version", 0) + 1
            clear_market()
            st.session_state.flash = f"Saved {len(txs)} transaction(s)."
            st.rerun()
        except Exception as exc:
            # API key never enters this error path.
            st.error(f"Nothing was saved. Validation failed: {validation_message(exc)}")
    if right.button("Cancel entire batch"):
        st.session_state.pop("pending", None)
        st.rerun()
    return current_rows


def manual_form():
    st.subheader("Manual transaction entry")
    with st.form("manual_entry", clear_on_submit=False):
        c1, c2, c3 = st.columns(3)
        kind = c1.selectbox("Transaction type", ["BUY", "SELL", "DIVIDEND", "SPLIT", "FEE"])
        ticker = c2.text_input("Ticker (optional for standalone fee)")
        company = c3.text_input("Company name (optional)")
        c1, c2, c3 = st.columns(3)
        day = c1.date_input("Execution date", value=datetime.now(LOCAL_TZ).date())
        clock = c2.time_input("Execution time · Asia/Jerusalem", value=datetime.min.time())
        precision = c3.selectbox("Time precision", ["date", "time"], help="Date-only trades use midnight. Same-time trades use insertion order; splits go first.")
        c1, c2, c3 = st.columns(3)
        quantity = c1.text_input("Shares · BUY/SELL or reinvested dividend", "")
        price = c2.text_input("Execution price · BUY/SELL or reinvested dividend", "")
        total = c3.text_input("Gross amount · DIVIDEND/FEE", "", help="For trades, gross is calculated from your entered shares and execution price.")
        reinvest = st.checkbox("Reinvest dividend in the same stock", value=True,
            help="For DIVIDEND, enter gross income and either the additional share quantity or the actual reinvestment price. Leave unchecked when recording a separate reinvestment BUY.")
        c1, c2, c3 = st.columns(3)
        fees = c1.text_input("Fees / dividend withholding", "0")
        currency = c2.text_input("Currency", "USD")
        fx = c3.text_input("Execution FX · USD per currency unit", "1", help="For non-USD entries enter the actual execution-date rate.")
        c1, c2, c3 = st.columns(3)
        ratio = c1.text_input("Split ratio · new / old", "", help="4 for a 4-for-1 split, 0.1 for a 1-for-10 reverse split")
        broker = c2.text_input("Broker", "")
        ref = c3.text_input("Broker transaction reference", "")
        exchange = st.text_input("Exchange (optional)")
        notes = st.text_input("Notes (optional)")
        submit = st.form_submit_button("Preview manual transaction")
    if submit:
        try:
            is_trade = kind in ("BUY", "SELL")
            is_reinvestment = kind == "DIVIDEND" and reinvest
            shares = Decimal(quantity) if quantity and (is_trade or is_reinvestment) else None
            execution_price = Decimal(price) if price and (is_trade or is_reinvestment) else None
            if is_reinvestment:
                net = Decimal(total) - Decimal(fees)
                if shares is None and execution_price is None:
                    raise ValueError("Enter reinvestment share quantity or execution price for this dividend")
                if shares is None:
                    shares = net / execution_price
                elif execution_price is None:
                    execution_price = net / shares
            tx = Transaction(type=kind, ticker=ticker, company_name=company, exchange=exchange,
                executed_at=datetime.combine(day, clock, LOCAL_TZ), time_precision=precision,
                quantity=shares, price=execution_price,
                total_value=Decimal(quantity) * Decimal(price) if is_trade else (Decimal(total) if kind != "SPLIT" else Decimal(0)),
                fees=Decimal(fees), currency=currency.upper(), fx_rate=Decimal(fx),
                split_ratio=Decimal(ratio) if kind == "SPLIT" else None, broker=broker, broker_reference=ref, notes=notes)
            stage([tx])
            st.rerun()
        except (ValueError, ArithmeticError) as exc:
            st.error(str(exc))
