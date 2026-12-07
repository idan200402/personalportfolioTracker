from datetime import datetime, timezone
from types import SimpleNamespace

from models.extraction import DraftTransaction, ExtractionResult
from services.ai_parser import AIParser, MODEL, extraction_error_message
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


def test_missing_facts_are_questions_not_market_price_substitutions():
    unknown = DraftTransaction(ticker_candidates=["GOOG", "GOOGL"], type="BUY", quantity="10",
        executed_at="2025-01-01", execution_status="executed")
    txs, issues = resolve_drafts(ExtractionResult(transactions=[unknown], questions=[]), [], "natural_language", "Google")
    assert not txs
    assert all(word in issues[0] for word in ("price", "fees", "currency", "GOOG", "GOOGL"))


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
