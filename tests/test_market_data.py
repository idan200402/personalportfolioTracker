from datetime import date
from decimal import Decimal

from database import Repository
from services.market_data import History, MarketDataService, Quote, normalize_currency, unadjust_splits


class FakeMarket:
    broken = False
    history_calls = 0

    def quote(self, ticker):
        if self.broken:
            raise ConnectionError()
        return Quote(ticker, "42", "USD", "2025-01-01", "2025-01-01T12:00:00+00:00")

    def history(self, ticker, start):
        from models.transaction import utc_now
        self.history_calls += 1
        if self.broken:
            raise ConnectionError()
        return History(ticker, "USD", {"2025-01-01": "42"}, {}, utc_now().isoformat(), start.isoformat())

    def security(self, ticker):
        return dict(ticker=ticker, company_name="Test", exchange="NASDAQ", currency="USD")


def test_cache_fallback_missing_data_and_validation(tmp_path):
    repo = Repository(tmp_path / "x.db")
    provider = FakeMarket()
    market = MarketDataService(repo, provider)
    quotes, errors = market.quotes(["TEST"])
    assert quotes["TEST"].price == "42" and not errors
    provider.broken = True
    quotes, errors = market.quotes(["TEST", "MISSING"])
    assert quotes["TEST"].cached and "MISSING" not in quotes and errors
    assert market.validate_ticker("TEST")["ticker"] == "TEST"


def test_split_unadjustment_including_reverse_splits():
    prices = {"2025-01-01": "25", "2025-01-03": "30", "2025-01-05": "300"}
    splits = {"2025-01-02": "4", "2025-01-04": "0.1"}
    assert unadjust_splits(prices, splits) == {"2025-01-01": "10.0", "2025-01-03": "3.0", "2025-01-05": "300"}


def test_historical_cache_and_dated_fx(tmp_path):
    market = MarketDataService(Repository(tmp_path / "x.db"), FakeMarket())
    starts = {"TEST": date(2025, 1, 1)}
    history, errors = market.histories(starts)
    market.histories(starts)
    assert market.provider.history_calls == 1 and not errors
    market.provider.broken = True
    history, errors = market.histories(starts, force=True)
    assert history["TEST"].prices and errors
    assert market.fx("ILS", date(2025, 1, 1)) is None
    market.set_fx("ILS", date(2025, 1, 1), "0.25")
    assert market.fx("ILS", date(2025, 1, 1)) == Decimal("0.25")
    assert market.fx("ILS", date(2025, 1, 2)) is None
    assert normalize_currency("GBp") == ("GBP", Decimal("0.01"))


def test_dividend_price_estimate_requires_exact_date_and_currency(tmp_path):
    import pytest
    market = MarketDataService(Repository(tmp_path / "dividend.db"), FakeMarket())
    price, note = market.dividend_reinvestment_price("TEST", date(2025, 1, 1), "USD")
    assert price == 42 and "ESTIMATED" in note and "2025-01-01" in note
    with pytest.raises(ValueError, match="no closing price"):
        market.dividend_reinvestment_price("TEST", date(2025, 1, 2), "USD")
    with pytest.raises(ValueError, match="currency"):
        market.dividend_reinvestment_price("TEST", date(2025, 1, 1), "EUR")
