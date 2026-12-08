from unittest.mock import patch
from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_dashboard_and_all_pages_work_without_openai(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from database import Repository
    from pages import ai_entry, closed_positions, open_positions, settings, transaction_history
    from ui.dashboard import load_context
    import streamlit as st

    repo = Repository(tmp_path / "ui.db")
    with patch("database.Repository", return_value=repo), patch("dotenv.load_dotenv"), patch("services.ai_parser.AIParser.extract", side_effect=AssertionError("Dashboard called AI")):
        app = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=15).run()
        assert not app.exception
        assert len(app.metric) == 6
    for module in (open_positions, closed_positions, transaction_history, ai_entry, settings):
        # A standalone page harness supplies the same app context without network calls.
        script = f"""
import streamlit as st
from database import Repository
from ui.dashboard import load_context
from pages import {module.__name__.split('.')[-1]} as page
st.session_state.context = load_context(Repository({str(repo.path)!r}))
page.render()
"""
        page = AppTest.from_string(script, default_timeout=15).run()
        assert not page.exception, module.__name__


def test_preview_requires_confirmation_and_saves_once(tmp_path):
    from database import Repository
    repo = Repository(tmp_path / "preview.db")
    script = f"""
import streamlit as st
from database import Repository
from services.market_data import MarketDataService
from tests.test_accounting import tx
from tests.test_market_data import FakeMarket
from ui.common import stage, preview
repo = Repository({str(repo.path)!r})
st.session_state.context = dict(repo=repo, market=MarketDataService(repo, FakeMarket()))
if 'initialized' not in st.session_state:
    stage([tx(), tx('SELL', price='50', day=2)])
    st.session_state.initialized = True
preview()
"""
    app = AppTest.from_string(script).run()
    assert not app.exception and app.button[0].disabled
    assert repo.list_transactions() == []
    app.checkbox[0].check().run()
    app.button[0].click().run()
    assert not app.exception and len(repo.list_transactions()) == 2
    app.run()
    assert len(repo.list_transactions()) == 2


def test_funded_dashboard_matches_lifetime_loss_with_no_ai(tmp_path):
    from database import Repository
    from tests.test_accounting import tx
    repo = Repository(tmp_path / "dashboard.db")
    repo.insert_batch([tx(), tx("SELL", price="50", day=2), tx(ticker="OTHER", quantity="10", price="100")], "seed")
    script = f"""
import streamlit as st
from database import Repository
from ui.dashboard import load_context
from pages.overview import render
st.session_state.context = load_context(Repository({str(repo.path)!r}))
render()
"""
    from services.market_data import History, Quote
    quote = Quote("OTHER", "200", "USD", "2025-01-04", "2025-01-04T12:00:00+00:00")
    def history(ticker, start):
        return History(ticker, "USD", {"2025-01-01": "100"}, {}, "2025-01-04T12:00:00+00:00", start.isoformat())
    with patch("services.market_data.YFinanceProvider.quote", return_value=quote), patch("services.market_data.YFinanceProvider.history", side_effect=history), patch("services.ai_parser.AIParser.extract", side_effect=AssertionError("AI forbidden")):
        app = AppTest.from_string(script, default_timeout=20).run()
    assert not app.exception
    assert [m.value for m in app.metric][3] == "$-4,000.00"


def test_screenshot_defaults_and_opt_in_dividend_estimate_reach_confirmation(tmp_path):
    from database import Repository
    repo = Repository(tmp_path / "ai-defaults.db")
    script = f"""
import streamlit as st
from database import Repository
from models.extraction import DraftTransaction, ExtractionResult
from services.market_data import MarketDataService
from tests.test_market_data import FakeMarket
from pages.ai_entry import render
repo = Repository({str(repo.path)!r})
st.session_state.context = dict(repo=repo, market=MarketDataService(repo, FakeMarket()))
if 'initialized' not in st.session_state:
    st.session_state.ai_draft = ExtractionResult(transactions=[
        DraftTransaction(ticker='TEST', type='BUY', executed_at='2025-01-01', quantity='1', price='42',
                         fees=None, currency=None, execution_status='executed'),
        DraftTransaction(ticker='TEST', type='DIVIDEND', executed_at='2025-01-01', total_value='5.89',
                         fees=None, currency=None, execution_status='executed')], questions=[])
    st.session_state.ai_source = 'screenshot'
    st.session_state.ai_original = 'history.png'
    st.session_state.initialized = True
render()
"""
    app = AppTest.from_string(script, default_timeout=15).run()
    assert not app.exception
    next(c for c in app.checkbox if c.label.startswith("Estimate missing dividend")).check().run()
    next(b for b in app.button if b.label == "Validate draft and open confirmation preview").click().run()
    assert not app.exception and not app.error
    assert any("ESTIMATED dividend reinvestment" in w.value for w in app.warning)
    assert repo.list_transactions() == []
    next(c for c in app.checkbox if c.label.startswith("I confirm these executed")).check().run()
    next(b for b in app.button if b.label == "Confirm and save").click().run()
    assert not app.exception and not app.error
    saved = repo.list_transactions()
    assert len(saved) == 2
    assert all(t.fees == 0 and t.currency == "USD" for t in saved)
    assert saved[1].type == "DIVIDEND" and saved[1].quantity > 0
