from textwrap import indent
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from database import Repository
from models.extraction import DraftTransaction, ExtractionResult


def purchase(ticker="MSFT", price="100", status="executed"):
    return DraftTransaction(ticker=ticker, type="BUY", executed_at="2025-01-01",
                            quantity="1", price=price, execution_status=status)


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    repo = Repository(tmp_path / "chat.db")

    def create(seed=""):
        script = f"""
import streamlit as st
from database import Repository
from models.extraction import DraftTransaction, ExtractionResult
from services.market_data import MarketDataService
from tests.test_market_data import FakeMarket
from pages.ai_entry import render
repo = Repository({str(repo.path)!r})
st.session_state.context = dict(repo=repo, market=MarketDataService(repo, FakeMarket()))
if 'chat_initialized' not in st.session_state:
    st.session_state.chat_initialized = True
{indent(seed, '    ')}
render()
"""
        return AppTest.from_string(script, default_timeout=15).run()

    return repo, create


def assert_pinned(app):
    assert not app.exception
    assert len(app.chat_input) == 1
    assert app.chat_input[0].proto.is_auto_positioned_at_bottom


def test_followup_chat_corrects_current_batch_and_stays_pinned_after_toggling_and_saving(chat):
    repo, create = chat
    original = ExtractionResult(transactions=[purchase(status="unknown"), purchase("VOO", "42", "unknown")],
                                questions=["Were both purchases executed?"])
    app = create(f"""
st.session_state.ai_draft = ExtractionResult.model_validate_json({original.model_dump_json()!r})
st.session_state.ai_source = 'screenshot'
st.session_state.ai_original = 'history.png'
st.session_state.ai_images = {{'reviewed': b'processed-screenshot'}}
""")
    assert_pinned(app)
    first = ExtractionResult(transactions=[purchase(), purchase("VOO", "42")], questions=[], reply="Both purchases are now confirmed as executed.")
    second = ExtractionResult(transactions=[purchase(), purchase("VOO", "43")], questions=[], reply="Changed the second row's price to 43.")
    third = ExtractionResult(transactions=[purchase()], questions=[], reply="Removed the second row.")
    new_batch = ExtractionResult(transactions=[purchase("ASTS", "20")], questions=[])
    with patch("services.ai_parser.AIParser.extract", side_effect=[first, second, third, new_batch]) as extract:
        app.chat_input[0].set_value("Both were executed").run()
        assert_pinned(app)
        assert repo.list_transactions() == []
        assert len(app.session_state["pending"]["rows"]) == 2
        assert extract.call_args.kwargs["previous"].transactions[0].execution_status == "unknown"
        assert extract.call_args.args[1] == [(b"processed-screenshot", "image/png")]

        app.chat_input[0].set_value("The second row's price should be 43").run()
        assert_pinned(app)
        assert app.session_state["pending"]["rows"][1]["price"] == "43"
        assert len(extract.call_args.kwargs["history"]) >= 3
        assert any("Were both purchases executed?" in m["content"] for m in extract.call_args.kwargs["history"])

        # A chat correction must also see edits already made in the confirmation table.
        token = app.session_state["pending"]["token"]
        app.session_state["preview_" + token] = {"edited_rows": {0: {"price": "101", "total_value": "101"}},
                                                  "added_rows": [], "deleted_rows": []}
        app.chat_input[0].set_value("Remove the second row").run()
        assert_pinned(app)
        assert extract.call_args.kwargs["previous"].transactions[1].price == "43"
        assert extract.call_args.kwargs["previous"].transactions[0].price == "101"
        assert len(app.session_state["pending"]["rows"]) == 1
        conversation = app.session_state["ai_messages"].copy()
        next(c for c in app.checkbox if c.label.startswith("Automatically reinvest")).uncheck().run()
        assert_pinned(app)
        assert app.session_state["ai_messages"] == conversation
        assert extract.call_count == 3

        next(c for c in app.checkbox if c.label.startswith("I confirm these executed")).check().run()
        next(b for b in app.button if b.label == "Confirm and save").click().run()
        assert_pinned(app)
        assert len(repo.list_transactions()) == 1
        assert "Saved 1 transaction" in app.session_state["ai_messages"][-1]["content"]

        app.chat_input[0].set_value("Now add an ASTS purchase to a new batch").run()
        assert_pinned(app)
        assert extract.call_args.kwargs["previous"] is None
        assert extract.call_args.kwargs["history"] == []
        assert extract.call_args.args[1] == []
        assert len(repo.list_transactions()) == 1
        assert [r["ticker"] for r in app.session_state["pending"]["rows"]] == ["ASTS"]


def test_failed_request_keeps_feedback_and_draft_available_for_retry(chat):
    repo, create = chat
    original = ExtractionResult(transactions=[purchase(status="unknown")], questions=["Was it executed?"])
    app = create(f"st.session_state.ai_draft = ExtractionResult.model_validate_json({original.model_dump_json()!r})")
    fixed = ExtractionResult(transactions=[purchase()], questions=[])
    with patch("services.ai_parser.AIParser.extract", side_effect=[RuntimeError("private transport details"), fixed]) as extract:
        app.chat_input[0].set_value("Yes, it was executed").run()
        assert_pinned(app)
        assert app.session_state["ai_draft"] == original
        assert "No transactions were saved" in app.session_state["ai_messages"][-1]["content"]
        assert "private transport details" not in app.session_state["ai_messages"][-1]["content"]
        app.run()
        assert extract.call_count == 1
        app.chat_input[0].set_value("Retry that correction").run()
        assert_pinned(app)
        assert extract.call_args.kwargs["previous"] == original
        assert "pending" in app.session_state
        assert repo.list_transactions() == []


def test_chat_can_update_reinvestment_options_and_preview_without_manual_edits(chat):
    repo, create = chat
    app = create()
    dividend = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-01",
                                total_value="5.89", execution_status="executed")
    result = ExtractionResult(transactions=[dividend], questions=[], reply="Enabled same-stock reinvestment with a closing-price estimate.",
                              reinvest_dividends=True, estimate_dividends=True)
    with patch("services.ai_parser.AIParser.extract", return_value=result) as extract:
        app.chat_input[0].set_value("Reinvest this dividend and estimate shares using that day's closing price").run()
        assert_pinned(app)
        assert app.session_state["ai_estimate_dividends"] is True
        assert any("ESTIMATED dividend reinvestment" in w.value for w in app.warning)
        assert app.session_state["pending"]["rows"][0]["quantity"] is not None
        next(c for c in app.checkbox if c.label.startswith("Automatically reinvest")).uncheck().run()
        assert_pinned(app)
        assert app.session_state["pending"]["rows"][0]["quantity"] is None
        assert extract.call_count == 1
        assert repo.list_transactions() == []


def test_start_over_clears_conversation_and_attachments_without_calling_ai(chat):
    _, create = chat
    app = create("""
st.session_state.ai_messages = [{'role': 'user', 'content': 'Old batch'}]
st.session_state.ai_images = {'old': b'old-image'}
""")
    with patch("services.ai_parser.AIParser.extract", side_effect=AssertionError("Unexpected API call")):
        next(b for b in app.button if b.label == "New chat / start over").click().run()
        assert_pinned(app)
        assert app.session_state["ai_messages"] == []
        assert "ai_images" not in app.session_state
        assert "ai_draft" not in app.session_state
        assert app.session_state["ai_upload_version"] == 1


def test_existing_draft_with_blank_price_opens_preview_without_another_ai_request(chat):
    from decimal import Decimal
    repo, create = chat
    original = ExtractionResult(transactions=[DraftTransaction(ticker="MSFT", type="BUY",
        executed_at="2025-01-02", quantity="0.0144", total_value="6.34", execution_status="executed")],
        questions=["Please provide price"])
    app = create(f"""
st.session_state.ai_draft = ExtractionResult.model_validate_json({original.model_dump_json()!r})
st.session_state.ai_source = 'screenshot'
st.session_state.ai_issues = ['Row 1 (MSFT): please provide price']
""")
    with patch("services.ai_parser.AIParser.extract", side_effect=AssertionError("Unexpected API call")):
        next(b for b in app.button if b.label == "Validate draft and open confirmation preview").click().run()
        assert_pinned(app)
        assert not app.error
        assert repo.list_transactions() == []
        row = app.session_state["pending"]["rows"][0]
        assert row["total_value"] == "6.34"
        assert abs(Decimal(row["price"]) * Decimal(row["quantity"]) - Decimal("6.34")) < Decimal("1e-20")
        next(c for c in app.checkbox if c.label.startswith("I confirm these executed")).check().run()
        next(b for b in app.button if b.label == "Confirm and save").click().run()
        assert_pinned(app)
        saved = repo.list_transactions()
        assert len(saved) == 1 and saved[0].price == Decimal(row["price"])
