import streamlit as st
from ui.common import context
from ui.dashboard import positions_table


def render():
    st.title("Closed positions")
    st.caption("Realized gains and losses remain part of lifetime performance after a sale.")
    positions_table(context(), closed=True)
