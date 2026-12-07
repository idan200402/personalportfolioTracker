import streamlit as st
from ui.common import context
from ui.dashboard import cards, charts, positions_table, price_status


def render():
    ctx = context()
    st.title("Portfolio overview")
    st.caption("Your complete investment history · USD reporting · Local SQLite ledger")
    cards(ctx["metrics"])
    price_status(ctx)
    st.subheader("Open positions")
    positions_table(ctx)
    charts(ctx)
