import os
from datetime import datetime

import streamlit as st

from models.transaction import LOCAL_TZ
from services.ai_parser import MODEL, REASONING_EFFORT
from ui.common import clear_market, context


def render():
    ctx = context()
    repo = ctx["repo"]
    st.title("Settings")
    st.subheader("Local configuration")
    st.write(f"Database: `{repo.path.resolve()}`")
    st.write("Reporting currency: USD · Accounting: pooled FIFO · Local timezone: Asia/Jerusalem")
    st.write("OpenAI API key: " + ("configured" if os.getenv("OPENAI_API_KEY") else "not configured · manual entry and dashboard remain available"))
    st.caption(f"Put OPENAI_API_KEY in the project's .env file, then reload the page. The key is never displayed or stored in SQLite. AI model: {MODEL}; reasoning: {REASONING_EFFORT}. Extraction is sent only when you send a message or press Send screenshots.")
    st.subheader("Dated valuation exchange rates")
    st.caption("Enter USD per 1 unit of quote currency for the exact price date. Execution FX belongs on each transaction. Historical charts require rates for every foreign price session. No rate is silently carried forward.")
    with st.form("fx"):
        currency = st.text_input("Quote currency · ISO code", "ILS")
        day = st.date_input("Price session date", datetime.now(LOCAL_TZ).date())
        rate = st.text_input("USD per currency unit")
        if st.form_submit_button("Save dated FX rate"):
            try:
                if len(currency) != 3 or not currency.isalpha() or currency.upper() == "USD":
                    raise ValueError("Enter a non-USD three-letter currency code")
                ctx["market"].set_fx(currency.upper(), day, rate)
                st.success("Dated FX rate saved. Reload the page to recalculate.")
            except (ValueError, ArithmeticError) as exc:
                st.error(str(exc))
    with ctx["repo"].connect() as con:
        fx_rows = [dict(currency_date=row[0], values=row[1]) for row in con.execute("SELECT key,payload FROM cache WHERE namespace=? ORDER BY key", ("fx",))]
    if fx_rows:
        st.dataframe(fx_rows, hide_index=True)
    st.subheader("Backup and restore")
    st.download_button("Download complete SQLite backup", repo.backup_bytes(),
                       f"portfolio-{datetime.now(LOCAL_TZ):%Y%m%d-%H%M%S}.sqlite3", "application/octet-stream")
    upload = st.file_uploader("Restore a tracker SQLite backup", type=["sqlite3", "db"])
    confirm = st.checkbox("Replace the active database with this backup. An automatic pre-restore backup will be kept locally.")
    if st.button("Restore database", disabled=upload is None or not confirm):
        try:
            folder = repo.path.parent / "backups"
            folder.mkdir(exist_ok=True)
            backup_path = folder / f"before-restore-{datetime.now(LOCAL_TZ):%Y%m%d-%H%M%S-%f}.sqlite3"
            backup_path.write_bytes(repo.backup_bytes())
            repo.restore_bytes(upload.getvalue())
            clear_market()
            st.session_state.pop("pending", None)
            st.session_state.pop("ai_draft", None)
            st.session_state.flash = "Backup restored. A pre-restore copy is in data/backups."
            st.rerun()
        except Exception as exc:
            st.error(f"Restore failed: {exc}")
    st.subheader("Accounting conventions")
    st.write("Buy fees enter acquisition cost; sale fees reduce proceeds; dividend fees reduce income; standalone fees are subtracted once. Total fees is an informational total and is not subtracted again. Split ratios change quantities while preserving total cost basis.")
    st.write("AI imports default blank fees to 0 and blank currency to USD. Dividends default to reinvestment in the same stock: the net dividend buys fractional shares and adds the same amount to cost basis. Closing-price estimates require the estimate option and are labeled in the preview and saved notes. Disable automatic reinvestment if the broker supplies separate BUY rows.")
    st.write("No cash ledger, deposits, withdrawals, margin, short sales, options or tax calculations. Position unrealized return divides by remaining cost basis. No cash-flow-adjusted portfolio return is presented. Use broker statements to verify transaction facts and corporate actions.")
