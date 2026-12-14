from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from models.extraction import DraftTransaction, ExtractionResult
from services.ai_parser import AIParser, MODEL, REASONING_EFFORT, extraction_error_message
from services.entry import duplicate_warnings, resolve_drafts
from tests.test_accounting import tx


class FakeResponses:
    def __init__(self, parsed):
        self.parsed, self.calls = parsed, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_parsed=self.parsed)


def draft(**kwargs):
    return DraftTransaction(**dict(ticker="MSFT", type="BUY", executed_at="2025-01-02T00:00:00+02:00",
        quantity="10", price="480", fees="0", currency="USD", execution_status="executed", **kwargs))


def test_extract_multiple_with_mocked_responses_and_minimal_context():
    first = draft()
    second = first.model_copy(update={"ticker": "ASTS", "type": "SELL", "quantity": "5", "price": "65"})
    response = FakeResponses(ExtractionResult(transactions=[first, second], questions=[]))
    parser = AIParser(client=SimpleNamespace(responses=response))
    result = parser.extract("Bought MSFT and sold ASTS", now=datetime(2025, 1, 3, tzinfo=timezone.utc))
    txs, issues = resolve_drafts(result, [tx(ticker="ASTS", quantity="5")], "natural_language", "input")
    assert len(txs) == 2 and issues == []
    call = response.calls[0]
    assert call["model"] == MODEL and call["store"] is False
    assert call["model"] == "gpt-5.4"
    assert call["reasoning"] == {"effort": REASONING_EFFORT} == {"effort": "medium"}
    assert "Asia/Jerusalem" in call["input"][1]["content"][0]["text"]
    assert "portfolio" not in call["input"][1]["content"][0]["text"]


def test_vision_multiple_screenshots_and_clarification_state():
    previous = ExtractionResult(transactions=[draft(), draft().model_copy(update={"ticker": "VOO"})], questions=["Which broker?"])
    responses = FakeResponses(previous)
    parser = AIParser(client=SimpleNamespace(responses=responses))
    result = parser.extract("Blink", [(b"image1", "image/png"), (b"image2", "image/png")], previous=previous)
    content = responses.calls[0]["input"][1]["content"]
    assert len([c for c in content if c["type"] == "input_image"]) == 2
    assert "previous_draft" in content[0]["text"]
    assert len(result.transactions) == 2


def test_clarification_receives_conversation_and_current_preferences_only():
    import json
    previous = ExtractionResult(transactions=[draft()], questions=["Which row is wrong?"])
    responses = FakeResponses(previous)
    parser = AIParser(client=SimpleNamespace(responses=responses))
    history = [{"role": "user", "content": "The screenshot contains two purchases", "screenshots": 2},
               {"role": "assistant", "content": "Which row is wrong?"}]
    parser.extract("The second row is a sale", previous=previous, history=history,
                   settings={"reinvest_dividends": True, "estimate_dividends": False})
    context = json.loads(responses.calls[0]["input"][1]["content"][0]["text"])
    assert context["message"] == "The second row is a sale"
    assert context["conversation"] == [{"role": m["role"], "content": m["content"]} for m in history]
    assert context["previous_draft"] == previous.model_dump()
    assert context["import_settings"] == {"reinvest_dividends": True, "estimate_dividends": False}


def test_missing_facts_are_questions_not_market_price_substitutions():
    unknown = DraftTransaction(ticker_candidates=["GOOG", "GOOGL"], type="BUY", quantity="10",
        executed_at="2025-01-01", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[unknown], questions=[]), [], "natural_language", "Google")
    assert not txs
    assert all(word in issues[0] for word in ("price", "GOOG", "GOOGL"))
    assert "fees" not in issues[0] and "currency" not in issues[0]


@pytest.mark.parametrize("fields", [{}, {"fees": None, "currency": None},
                                     {"fees": "", "currency": ""}, {"fees": "  ", "currency": "  "}])
def test_blank_import_fees_and_currency_use_defaults(fields):
    row = DraftTransaction(ticker="MSFT", type="BUY", executed_at="2025-01-02",
        quantity="8.6392", price="362.30", execution_status="executed", **fields)
    assert row.fees == "0" and row.currency == "USD"
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not issues and len(txs) == 1
    assert txs[0].fees == 0 and txs[0].currency == "USD" and txs[0].fx_rate == 1


def test_defaults_also_apply_to_preexisting_drafts():
    row = draft().model_copy(update={"fees": None, "currency": None})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not issues and txs[0].fees == 0 and txs[0].currency == "USD"


@pytest.mark.parametrize("source", ["screenshot", "natural_language"])
@pytest.mark.parametrize("blank", [None, "", "  "])
@pytest.mark.parametrize("kind,ticker,quantity,total", [
    ("BUY", "HACK", "18.108", "2499.99"),
    ("BUY", "MSFT", "0.0144", "6.34"),
    ("SELL", "NOW", "61.3986", "4972.66"),
    ("BUY", "NOW", "61.3986", "4999.99"),
    ("SELL", "NOW", "66.2043", "5363.21"),
])
def test_trade_price_is_derived_from_screenshot_quantities_and_gross(source, blank, kind, ticker, quantity, total):
    from decimal import Decimal
    row = DraftTransaction(ticker=ticker, type=kind, executed_at="2025-01-02",
        quantity=quantity, price=blank, total_value=total, fees="1.25", execution_status="executed")
    existing = [tx(ticker=ticker)] if kind == "SELL" else []
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), existing, source, "input")
    assert not issues and len(txs) == 1
    trade = txs[0]
    assert trade.quantity == Decimal(quantity) and trade.total_value == Decimal(total)
    assert abs(trade.price * trade.quantity - trade.total_value) < Decimal("1e-20")
    assert trade.fees == Decimal("1.25") and "Unit price derived from gross amount" in trade.notes
    assert row.price == blank  # Derivation must not turn a source fact into a supplied price.


def test_trade_quantity_is_derived_from_gross_and_exact_price():
    from decimal import Decimal
    row = draft().model_copy(update={"quantity": None, "price": "400", "total_value": "6.34", "fees": "1"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "natural_language", "input")
    assert not issues and txs[0].quantity == Decimal("0.01585")
    assert "Share quantity derived" in txs[0].notes


@pytest.mark.parametrize("price,rounded", [("0", False), ("400", True)])
def test_missing_quantity_cannot_be_derived_from_zero_or_rounded_price(price, rounded):
    row = draft().model_copy(update={"quantity": None, "price": price, "price_is_rounded": rounded, "total_value": "6.34"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "input")
    assert not txs and "actual share quantity" in issues[0]


@pytest.mark.parametrize("changes", [
    {"quantity": "0"}, {"quantity": "-1"}, {"quantity": "NaN"},
    {"quantity": "Infinity"}, {"quantity": "not-a-number"},
    {"total_value": "-1"}, {"total_value": "NaN"}, {"total_value": "Infinity"},
])
def test_invalid_source_values_do_not_produce_a_derived_price(changes):
    row = draft().model_copy(update={"price": None, "total_value": "100", **changes})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "input")
    assert not txs and len(issues) == 1


def test_derived_price_is_recomputed_when_gross_is_corrected():
    row = draft().model_copy(update={"price": None, "quantity": "2", "total_value": "100"})
    result = ExtractionResult(transactions=[row], questions=[])
    first, issues = resolve_drafts(result, [], "screenshot", "input")
    assert not issues and first[0].price == 50
    row.total_value = "120"
    second, issues = resolve_drafts(result, [], "screenshot", "input")
    assert not issues and second[0].price == 60


def test_all_shares_resolves_quantity_before_deriving_price_from_gross():
    from decimal import Decimal
    sell = draft().model_copy(update={"ticker": "TEST", "type": "SELL", "quantity": None,
        "quantity_mode": "all", "price": None, "total_value": "1000", "executed_at": "2025-01-03"})
    existing = [tx(quantity="0.5"), tx("SPLIT", day=2, split_ratio=Decimal(4)), tx(day=4)]
    txs, issues = resolve_drafts(ExtractionResult(transactions=[sell], questions=[]), existing, "natural_language", "input")
    assert not issues and txs[0].quantity == 2 and txs[0].price == 500


@pytest.mark.parametrize("rounded", [True, None])
@pytest.mark.parametrize("ticker,quantity,price,total", [
    ("NOW", "26.6019", "120.52", "3205.99"),
    ("MSFT", "8.6392", "362.30", "3129.97"),
    ("NOW", "23.3841", "85.53", "2000.00"),
])
def test_screenshot_rounded_average_price_preserves_actual_gross(ticker, quantity, price, total, rounded):
    from decimal import Decimal
    row = DraftTransaction(ticker=ticker, type="BUY", executed_at="2026-03-06",
        quantity=quantity, price=price, price_is_rounded=rounded, total_value=total, execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not issues and txs[0].total_value == Decimal(total)
    assert abs(txs[0].quantity * txs[0].price - Decimal(total)) <= Decimal("0.01")
    assert "rounded" in txs[0].notes


@pytest.mark.parametrize("rounded,total", [(False, "3205.99"), (True, "3100")])
def test_screenshot_inconsistent_totals_still_require_correction(rounded, total):
    row = DraftTransaction(ticker="NOW", type="BUY", executed_at="2026-03-06",
        quantity="26.6019", price="120.52", price_is_rounded=rounded, total_value=total, execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not txs and "Gross total" in issues[0]
    assert "NOW" in issues[0] and "Please check" in issues[0]
    assert "input_value" not in issues[0] and "pydantic.dev" not in issues[0]


def test_unknown_screenshot_precision_does_not_allow_large_rounding_adjustments():
    row = DraftTransaction(ticker="NOW", type="BUY", executed_at="2025-03-06",
        quantity="10", price="120", total_value="1196", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not txs and "Gross total mismatch" in issues[0]


def test_validation_feedback_omits_model_internals_and_original_input():
    row = draft().model_copy(update={"fees": "-2"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "private-path-and-source.png")
    assert not txs and "nonnegative" in issues[0]
    assert all(detail not in issues[0] for detail in ("input_value", "input_type", "private-path", "pydantic.dev", "validation error"))


def test_blank_fee_cell_overrides_a_balance_misread_as_fee():
    row = DraftTransaction(ticker="TEST", type="BUY", executed_at="2025-01-01",
        quantity="2", price="100", fees="0.42", fees_cell_text="", cash_balance_after="0.42", execution_status="executed")
    assert row.fees == "0"
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not issues and txs[0].fees == 0
    assert "cash_balance_after" not in txs[0].model_dump() and "fees_cell_text" not in txs[0].model_dump()


def test_balance_as_fee_is_flagged_instead_of_silently_charging_it():
    row = DraftTransaction(ticker="TEST", type="BUY", executed_at="2025-01-01",
        quantity="2", price="100", fees="0.42", fees_cell_text="0.42", cash_balance_after="0.42", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not txs and "cash balance" in issues[0]


def test_negative_expense_in_fee_column_reduces_net_proceeds_once():
    from decimal import Decimal
    from services.portfolio import replay
    row = DraftTransaction(ticker="TEST", type="SELL", executed_at="2025-01-02",
        quantity="1", price="110", total_value="110", fees="-1.25", fees_cell_text="-1.25",
        cash_balance_after="800.50", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [tx(quantity="1", price="100")], "screenshot", "history.png")
    assert not issues and txs[0].fees == Decimal("1.25")
    assert replay([tx(quantity="1", price="100"), *txs]).realized == Decimal("8.75")


def test_screenshot_dividend_reinvestment_uses_actual_next_day_buy_with_cash_remainder():
    from decimal import Decimal
    from services.portfolio import replay
    dividend = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="6.03", execution_status="executed")
    purchase = DraftTransaction(ticker="MSFT", type="BUY", executed_at="2025-01-03",
        quantity="0.0150", price="400.00", total_value="6.00", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[dividend, purchase], questions=[]), [], "screenshot", "history.png")
    assert not issues and len(txs) == 2
    state = replay(txs)
    assert state.positions["MSFT"].quantity == Decimal("0.0150")
    assert state.positions["MSFT"].cost == Decimal("6.00")
    assert state.dividends == Decimal("6.03") and state.total_fees == 0
    assert "remainder 0.03 USD" in txs[0].notes and txs[0].quantity is None


def test_unrelated_large_buy_is_not_assumed_to_be_dividend_reinvestment():
    dividend = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="6.03", execution_status="executed")
    purchase = draft().model_copy(update={"quantity": "2", "price": "400", "executed_at": "2025-01-03"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[dividend, purchase], questions=[]), [], "screenshot", "history.png")
    assert len(txs) == 1 and "reinvestment quantity or price" in issues[0]


def test_multiple_possible_reinvestment_buys_require_clarification_even_with_estimates():
    dividend = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="6.03", execution_status="executed")
    purchase = DraftTransaction(ticker="MSFT", type="BUY", executed_at="2025-01-03",
        quantity="0.0150", price="400.00", total_value="6.00", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[dividend, purchase, purchase], questions=[]), [], "screenshot", "history.png",
                               dividend_price_lookup=lambda *args: (_ for _ in ()).throw(AssertionError("Should not estimate")))
    assert len(txs) == 2 and "multiple BUY rows" in issues[0]


def test_explicit_foreign_currency_still_requires_execution_fx():
    row = draft().model_copy(update={"currency": "EUR", "fx_rate": None})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not txs and "fx_rate" in issues[0]


@pytest.mark.parametrize("sale_price,expected", [("110", "95"), ("90", "-105")])
def test_imported_nonzero_fees_reduce_profit_and_increase_loss(sale_price, expected):
    from decimal import Decimal
    from services.portfolio import replay, valuation
    buy = draft().model_copy(update={"price": "100", "fees": "2"})
    sell = draft().model_copy(update={"type": "SELL", "price": sale_price, "fees": "3",
                                     "executed_at": "2025-01-03"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[buy, sell], questions=[]), [], "screenshot", "history.png")
    assert not issues
    result = valuation(replay(txs), {})
    assert result["total_pnl"] == Decimal(expected)
    assert result["fees"] == 5


@pytest.mark.parametrize("facts", [{"quantity": "0.05"}, {"price": "100"},
                                  {"quantity": "0.05", "price": "100"}])
def test_dividend_reinvestment_uses_net_income_and_actual_facts(facts):
    from decimal import Decimal
    row = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="5.89", fees="0.89", execution_status="executed", **facts)
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row], questions=[]), [], "screenshot", "history.png")
    assert not issues and len(txs) == 1
    assert txs[0].quantity == Decimal("0.05") and txs[0].price == 100


def test_dividend_reinvestment_without_details_needs_an_explicit_estimate_choice():
    row = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="5.89", execution_status="executed")
    result = ExtractionResult(transactions=[row], questions=[])
    txs, issues = resolve_drafts(result, [], "screenshot", "history.png")
    assert not txs and "reinvestment quantity or price" in issues[0]
    assert "please provide fees" not in issues[0]
    calls = []
    def lookup(ticker, day, currency):
        calls.append((ticker, day.isoformat(), currency))
        return "100", "ESTIMATED dividend reinvestment"
    txs, issues = resolve_drafts(result, [], "screenshot", "history.png", dividend_price_lookup=lookup)
    assert not issues and txs[0].price == 100
    assert calls == [("MSFT", "2025-01-02", "USD")]
    assert "ESTIMATED" in txs[0].notes
    assert txs[0].quantity * txs[0].price == txs[0].total_value


def test_separate_broker_purchase_is_not_reinvested_twice():
    from decimal import Decimal
    from services.portfolio import replay
    row = DraftTransaction(ticker="MSFT", type="DIVIDEND", executed_at="2025-01-02",
        total_value="5", execution_status="executed")
    buy = draft().model_copy(update={"quantity": "0.05", "price": "100"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[row, buy], questions=[]), [], "screenshot", "history.png",
                               reinvest_dividends=False)
    assert not issues and txs[0].quantity is None
    assert replay(txs).positions["MSFT"].quantity == Decimal("0.05")


def test_all_shares_resolved_locally_at_execution_date_after_split():
    sell = draft().model_copy(update={"ticker": "TEST", "type": "SELL", "quantity": None,
        "quantity_mode": "all", "executed_at": "2025-01-03T12:00:00+00:00"})
    from decimal import Decimal
    existing = [tx(quantity="0.5"), tx("SPLIT", day=2, split_ratio=Decimal(4)), tx(day=4)]
    txs, issues = resolve_drafts(ExtractionResult(transactions=[sell], questions=[]), existing, "natural_language", "all")
    assert not issues and txs[0].quantity == 2


def test_duplicate_warnings_include_batch_overlaps_and_references():
    first = tx(broker="Blink", broker_reference="ABC")
    second = tx(broker="Blink", broker_reference="ABC", price="101")
    assert duplicate_warnings([second], [first])
    assert duplicate_warnings([tx(), tx()], [])


def test_reinvesting_previously_recorded_cash_dividend_still_warns_as_duplicate():
    from models.transaction import Transaction
    cash = tx("DIVIDEND", total_value="10")
    reinvested = Transaction.model_validate({**cash.model_dump(), "id": "reinvested",
                                           "quantity": "0.1", "price": "100"})
    assert duplicate_warnings([reinvested], [cash])


def test_same_timestamp_draft_split_precedes_sale_regardless_of_input_order():
    sale = draft().model_copy(update={"ticker": "TEST", "type": "SELL", "quantity": "200", "price": "60"})
    split = draft().model_copy(update={"ticker": "TEST", "type": "SPLIT", "quantity": None,
        "price": None, "split_ratio": "2", "total_value": "0"})
    txs, issues = resolve_drafts(ExtractionResult(transactions=[sale, split], questions=[]), [tx()], "natural_language", "split then sell")
    assert not issues and len(txs) == 2 and txs[0].type == "SPLIT"


def test_pending_and_unknown_orders_never_become_ledger_records():
    for status in ("pending", "cancelled", "rejected", "unknown"):
        result = ExtractionResult(transactions=[draft().model_copy(update={"execution_status": status})], questions=[])
        txs, issues = resolve_drafts(result, [], "screenshot", "screenshot.png")
        assert not txs and issues


def test_real_sdk_serialization_and_structured_response_with_mock_http():
    import json
    import httpx
    from openai import OpenAI
    expected = ExtractionResult(transactions=[draft()], questions=[])
    captured = []
    def handle(request):
        body = json.loads(request.content)
        captured.append(body)
        schema = body["text"]["format"]["schema"]
        def inspect(node):
            if isinstance(node, dict):
                assert "default" not in node
                if node.get("type") == "object":
                    assert set(node["required"]) == set(node["properties"])
                    assert node["additionalProperties"] is False
                for value in node.values():
                    inspect(value)
            elif isinstance(node, list):
                for value in node:
                    inspect(value)
        inspect(schema)
        return httpx.Response(200, json={"id": "resp_test", "object": "response", "created_at": 1,
            "model": MODEL, "status": "completed", "output": [{"id": "msg_test", "type": "message",
                "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": expected.model_dump_json(), "annotations": []}]}]})
    client = OpenAI(api_key="test-not-a-real-key", http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    assert AIParser(client=client).extract("קניתי עשר מניות") == expected
    assert captured[0]["model"] == MODEL
    assert captured[0]["reasoning"] == {"effort": "medium"}
    assert captured[0]["store"] is False


def test_api_error_diagnostics_never_include_credentials_or_raw_sdk_text():
    import httpx
    from openai import AuthenticationError, RateLimitError
    response = httpx.Response(401, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    secret = "sk-test-secret-that-must-never-be-shown"
    error = AuthenticationError(f"Incorrect API key provided: {secret}", response=response, body={"code": "invalid_api_key"})
    message = extraction_error_message(error)
    assert "401" in message and "Replace OPENAI_API_KEY" in message
    assert secret not in message
    quota = RateLimitError(secret, response=response, body={"code": "insufficient_quota"})
    assert "billing" in extraction_error_message(quota)
    assert secret not in extraction_error_message(quota)
