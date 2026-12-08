"""Replaceable market-data interface and persistent SQLite cache.

Yahoo Close is split-adjusted even with auto_adjust=False. Undo subsequent
splits to reconstruct actual date-specific per-share prices. Never use Adj Close
(which also adjusts dividends) with explicit dividend/split ledger events.
"""
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from models.transaction import utc_now


@dataclass
class Quote:
    ticker: str
    price: str
    currency: str
    session_date: str
    fetched_at: str
    previous_close: str | None = None
    session: str = "Daily bar close; may be delayed or intraday"
    cached: bool = False


@dataclass
class History:
    ticker: str
    currency: str
    prices: dict[str, str]
    splits: dict[str, str]
    fetched_at: str
    start: str


class MarketDataProvider(Protocol):
    def quote(self, ticker: str) -> Quote: ...
    def history(self, ticker: str, start: date) -> History: ...
    def security(self, ticker: str) -> dict: ...


def normalize_currency(currency):
    if currency in ("GBp", "GBX"):
        return "GBP", Decimal("0.01")
    if currency in ("ILA", "ILa"):
        return "ILS", Decimal("0.01")
    if not currency or len(currency) != 3:
        raise ValueError("Market data did not supply a supported quote currency")
    return currency.upper(), Decimal(1)


def unadjust_splits(prices: dict[str, str], splits: dict[str, str]):
    result = {}
    for day, value in prices.items():
        price = Decimal(value)
        for split_day, ratio in splits.items():
            if split_day > day:
                price *= Decimal(ratio)
        result[day] = str(price)
    return result


class YFinanceProvider:
    @staticmethod
    def _ticker(ticker):
        import yfinance as yf
        return yf.Ticker(ticker)

    def security(self, ticker):
        info = self._ticker(ticker).get_info()
        if info.get("quoteType") not in ("EQUITY", "ETF") or not info.get("symbol"):
            raise ValueError(f"{ticker} could not be validated as a stock or ETF")
        return dict(ticker=info["symbol"], company_name=info.get("longName", info.get("shortName", "")),
                    exchange=info.get("exchange", ""), currency=normalize_currency(info.get("currency"))[0])

    def quote(self, ticker):
        instrument = self._ticker(ticker)
        frame = instrument.history(period="5d", auto_adjust=False, actions=True, raise_errors=True, timeout=10)
        frame = frame.dropna(subset=["Close"])
        if frame.empty:
            raise ValueError(f"No price for {ticker}")
        currency, scale = normalize_currency(instrument.history_metadata.get("currency"))
        price = Decimal(str(frame.iloc[-1]["Close"])) * scale
        if not price.is_finite() or price <= 0:
            raise ValueError(f"Invalid market price for {ticker}")
        previous = str(Decimal(str(frame.iloc[-2]["Close"])) * scale) if len(frame) > 1 else None
        return Quote(ticker, str(price), currency, frame.index[-1].date().isoformat(),
                     utc_now().isoformat(), previous)

    def history(self, ticker, start):
        instrument = self._ticker(ticker)
        # Always fetch through today: future splits relative to an old bar must be undone.
        frame = instrument.history(start=start.isoformat(), end=(date.today() + timedelta(days=1)).isoformat(),
                                   auto_adjust=False, back_adjust=False, actions=True, raise_errors=True, timeout=15)
        if frame.empty:
            raise ValueError(f"No historical prices for {ticker}")
        currency, scale = normalize_currency(instrument.history_metadata.get("currency"))
        prices, splits = {}, {}
        for index, row in frame.iterrows():
            day = index.date().isoformat()
            if row.get("Stock Splits", 0) > 0:
                splits[day] = str(row["Stock Splits"])
            close = Decimal(str(row["Close"]))
            if close.is_finite() and close > 0:
                prices[day] = str(close * scale)
        return History(ticker, currency, unadjust_splits(prices, splits), splits,
                       utc_now().isoformat(), start.isoformat())


class MarketDataService:
    def __init__(self, repository, provider=None):
        self.repo = repository
        self.provider = provider or YFinanceProvider()

    def validate_ticker(self, ticker):
        old = self.repo.cache_get("security", ticker)
        if old:
            return old
        # A failure is never cached as a successful validation.
        info = self.provider.security(ticker)
        if info["ticker"].upper() != ticker.upper():
            raise ValueError(f"Provider resolved {ticker} to {info['ticker']}; confirm the correct symbol")
        self.repo.cache_set("security", ticker, info)
        return info

    def quotes(self, tickers, refresh=True):
        quotes, errors = {}, []
        for ticker in sorted(set(tickers)):
            quote = None
            if refresh:
                try:
                    quote = self.provider.quote(ticker)
                    self.repo.cache_set("quote", ticker, asdict(quote))
                except Exception:
                    errors.append(f"{ticker}: quote retrieval failed; using cache if available.")
            if quote is None:
                old = self.repo.cache_get("quote", ticker)
                if old:
                    quote = Quote(**{**old, "cached": True})
            if quote:
                quotes[ticker] = quote
            else:
                errors.append(f"{ticker}: no quote available. Valuation is incomplete.")
        return quotes, errors

    def histories(self, starts, force=False):
        result, errors = {}, []
        for ticker, start in starts.items():
            old = self.repo.cache_get("history", ticker)
            # Refresh once per UTC date, or if a correction extends the requested range.
            fresh = old and old["start"] <= start.isoformat() and old["fetched_at"][:10] == utc_now().date().isoformat()
            if force or not fresh:
                try:
                    history = self.provider.history(ticker, start)
                    self.repo.cache_set("history", ticker, asdict(history))
                    result[ticker] = history
                    continue
                except Exception:
                    errors.append(f"{ticker}: historical retrieval failed; charts may have gaps or stale data.")
            if old:
                result[ticker] = History(**old)
        return result, errors

    def fx(self, currency, day: date):
        if currency == "USD":
            return Decimal(1)
        stored = self.repo.cache_get("fx", f"{currency}:{day.isoformat()}")
        return Decimal(stored["rate"]) if stored else None

    def dividend_reinvestment_price(self, ticker, day: date, currency):
        """Opt-in estimate using the exact day's unadjusted close, never today's price."""
        histories, _ = self.histories({ticker: day})
        history = histories.get(ticker)
        value = history.prices.get(day.isoformat()) if history else None
        if value is None:
            raise ValueError(f"{ticker}: no closing price on {day.isoformat()}; provide the actual reinvestment quantity or price")
        if history.currency != currency:
            raise ValueError(f"{ticker}: closing-price currency {history.currency} differs from dividend currency {currency}; provide actual reinvestment details")
        price = Decimal(value)
        if not price.is_finite() or price <= 0:
            raise ValueError(f"{ticker}: invalid dividend reinvestment closing price")
        return price, f"ESTIMATED dividend reinvestment using {ticker} closing price {price} {currency} on {day.isoformat()}; actual broker execution may differ."

    def set_fx(self, currency, day, rate):
        rate = Decimal(str(rate))
        if not rate.is_finite() or rate <= 0:
            raise ValueError("FX rate must be a positive finite USD-per-currency amount")
        self.repo.cache_set("fx", f"{currency}:{day.isoformat()}", {"rate": str(rate)})
