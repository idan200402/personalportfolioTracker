import streamlit as st
from ui.common import context
from ui.dashboard import positions_table, price_status


def render():
    st.title("Open positions")
    positions_table(context())
    price_status(context())
