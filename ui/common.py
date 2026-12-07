from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pandas as pd
import streamlit as st

from models.transaction import LOCAL_TZ, Transaction
from services.entry import duplicate_warnings
from services.portfolio import replay

EDIT_FIELDS = ["ticker", "company_name", "exchange", "type", "executed_at", "time_precision",
               "quantity", "price", "total_value", "fees", "currency", "fx_rate", "split_ratio",
               "broker", "broker_reference", "notes"]


def context():
    return st.session_state.context


def money(value):
    return "Unavailable" if value is None else f"${value:,.2f}"


def display_frame(rows):
    return pd.DataFrame([{k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()} for row in rows])


def stage(transactions, label="Review transactions"):
    st.session_state.pending = dict(token=str(uuid4()), rows=[t.model_dump(mode="json") for t in transactions], label=label)


def clear_market():
    st.session_state.pop("market_fingerprint", None)


def preview():
    pending = st.session_state.get("pending")
    if not pending:
        return
    st.subheader(pending["label"])
    st.caption("Edit decimal values as text to preserve precision. Gross total excludes fees. Uncheck Keep to remove a row. Nothing is saved until confirmation.")
    rows = [{"Keep": True, **{k: row.get(k) or "" for k in EDIT_FIELDS}} for row in pending["rows"]]
    edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
        column_config={"Keep": st.column_config.CheckboxColumn(), "type": st.column_config.SelectboxColumn(options=["BUY", "SELL", "DIVIDEND", "SPLIT", "FEE"])},
        key="preview_" + pending["token"])
    txs, errors = [], []
    for index, row in enumerate(edited.to_dict("records")):
        if not row.pop("Keep"):
            continue
        try:
            data = {**pending["rows"][index], **row}
            for field in ("ticker", "quantity", "price", "split_ratio"):
                if data[field] == "":
                    data[field] = None
            txs.append(Transaction.model_validate(data))
        except ValueError as exc:
            errors.append(f"Row {index + 1}: {exc}")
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
            clear_market()
            st.session_state.flash = f"Saved {len(txs)} transaction(s)."
            st.rerun()
        except Exception as exc:
            # API key never enters this error path.
            st.error(f"Nothing was saved. Validation failed: {exc}")
    if right.button("Cancel entire batch"):
        st.session_state.pop("pending", None)
        st.rerun()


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
        quantity = c1.text_input("Shares · BUY/SELL", "")
        price = c2.text_input("Execution price · BUY/SELL", "")
        total = c3.text_input("Gross amount · DIVIDEND/FEE", "", help="For trades, gross is calculated from your entered shares and execution price.")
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
            tx = Transaction(type=kind, ticker=ticker, company_name=company, exchange=exchange,
                executed_at=datetime.combine(day, clock, LOCAL_TZ), time_precision=precision,
                quantity=Decimal(quantity) if is_trade else None, price=Decimal(price) if is_trade else None,
                total_value=Decimal(quantity) * Decimal(price) if is_trade else (Decimal(total) if kind != "SPLIT" else Decimal(0)),
                fees=Decimal(fees), currency=currency.upper(), fx_rate=Decimal(fx),
                split_ratio=Decimal(ratio) if kind == "SPLIT" else None, broker=broker, broker_reference=ref, notes=notes)
            stage([tx])
            st.rerun()
        except (ValueError, ArithmeticError) as exc:
            st.error(str(exc))
