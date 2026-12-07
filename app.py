"""Local portfolio tracker. AIParser is constructed only on explicit extraction."""
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from database import Repository
from pages import ai_entry, closed_positions, open_positions, overview, settings, transaction_history
from ui.dashboard import load_context


def main():
    # The local file is authoritative and can be corrected while the server runs.
    load_dotenv(Path(__file__).resolve().parent / ".env", override=True, encoding="utf-8-sig")
    st.set_page_config(page_title="Portfolio Ledger", page_icon="📈", layout="wide")
    st.markdown("<style>[data-testid='stMetricDelta'][style*='color']{font-weight:600} .block-container{padding-top:2rem} </style>", unsafe_allow_html=True)
    repo = Repository(Path(__file__).resolve().parent / "data" / "portfolio.sqlite3")
    with st.sidebar:
        st.title("Portfolio Ledger")
        st.caption("Local. Auditable. Complete.")
        st.caption("Light / dark mode: open the top-right app menu and choose your appearance.")
        refresh = st.button("Refresh market data", width="stretch")
        st.caption("USD · FIFO · Asia/Jerusalem")
    try:
        st.session_state.context = load_context(repo, force=refresh)
    except Exception:
        st.error("The local ledger could not be loaded or validated. Preserve your database and restore a known-good backup before continuing.")
        st.stop()
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))
    page = st.navigation([
        st.Page(overview.render, title="Overview", icon="📊", default=True, url_path="overview"),
        st.Page(open_positions.render, title="Open Positions", icon="📈", url_path="open-positions"),
        st.Page(closed_positions.render, title="Closed Positions", icon="🗂️", url_path="closed-positions"),
        st.Page(transaction_history.render, title="Transaction History", icon="📒", url_path="transactions"),
        st.Page(ai_entry.render, title="AI Transaction Entry", icon="✍️", url_path="ai-entry"),
        st.Page(settings.render, title="Settings", icon="⚙️", url_path="settings"),
    ])
    page.run()


if __name__ == "__main__":
    main()
