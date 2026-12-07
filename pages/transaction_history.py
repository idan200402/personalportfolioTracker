from uuid import uuid4

import pandas as pd
import streamlit as st

from database.repository import read_csv
from models.transaction import Transaction
from ui.common import EDIT_FIELDS, clear_market, context, manual_form, preview, stage


def render():
    ctx = context()
    repo, transactions = ctx["repo"], ctx["transactions"]
    st.title("Transaction history")
    st.caption("The ledger is the source of truth. Edits and deletions are audited and recalculate all later positions.")
    if transactions:
        filter_symbol = st.selectbox("Filter ticker", ["All"] + sorted({t.ticker for t in transactions if t.ticker}))
        rows = [t.model_dump(mode="json") for t in transactions if filter_symbol == "All" or t.ticker == filter_symbol]
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.info("Your ledger is empty. Add a manual trade below, import CSV, or use AI Transaction Entry.")
    st.download_button("Export all transactions · CSV", repo.export_csv(), "transactions.csv", "text/csv")
    manual_form()
    with st.expander("Import transactions from CSV"):
        st.caption("Use the export columns, or type,ticker,executed_at,quantity,price,total_value,fees,currency,fx_rate for trades. ISO dates; decimal text; gross total excludes fees. Non-USD rows require explicit execution FX. All rows are reviewed before saving.")
        uploaded = st.file_uploader("Transaction CSV", type=["csv"])
        if st.button("Preview CSV import", disabled=uploaded is None):
            try:
                rows = read_csv(uploaded.getvalue().decode("utf-8-sig"))
                if len(rows) > 10000:
                    raise ValueError("Import at most 10,000 rows at a time")
                txs = [Transaction.model_validate({**row, "source": "csv", "original_input": uploaded.name}) for row in rows]
                stage(txs, "Review CSV import")
                st.rerun()
            except (ValueError, UnicodeError) as exc:
                st.error(f"CSV import rejected: {exc}")
    preview()
    if transactions:
        with st.expander("Correct or delete a transaction"):
            selected = st.selectbox("Transaction", [t.id for t in transactions],
                format_func=lambda value: next(f"{t.executed_at.date()} · {t.type} {t.ticker or 'portfolio fee'} · {t.id[:8]}" for t in transactions if t.id == value))
            old = next(t for t in transactions if t.id == selected)
            data = old.model_dump(mode="json")
            edited = st.data_editor(pd.DataFrame([{k: data[k] or "" for k in EDIT_FIELDS}]),
                hide_index=True, width="stretch", key="correct_" + selected + old.modified_at.isoformat())
            confirm = st.checkbox("I confirm this correction or deletion and its effect on historical results", key="confirm_edit_" + selected)
            col1, col2 = st.columns(2)
            if col1.button("Save correction", disabled=not confirm):
                try:
                    changes = edited.to_dict("records")[0]
                    for key in ("ticker", "quantity", "price", "split_ratio"):
                        if changes[key] == "":
                            changes[key] = None
                    updated = Transaction.model_validate({**data, **changes})
                    if updated.ticker:
                        ctx["market"].validate_ticker(updated.ticker)
                    repo.replace(updated, old.modified_at)
                    clear_market()
                    st.session_state.flash = "Correction saved with audit history."
                    st.rerun()
                except Exception as exc:
                    st.error(f"Correction rejected: {exc}")
            if col2.button("Delete transaction", disabled=not confirm):
                try:
                    repo.delete(old.id, old.modified_at)
                    clear_market()
                    st.session_state.flash = "Transaction deleted; original record retained in audit history."
                    st.rerun()
                except ValueError as exc:
                    st.error(f"Deletion rejected: {exc}")
    with st.expander("Audit history"):
        st.dataframe(repo.audit_history(), hide_index=True, width="stretch")
