from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from models.transaction import Transaction
from services.portfolio import historical_series, replay, valuation


def tx(kind="BUY", quantity="100", price="100", day=1, ticker="TEST", **kwargs):
    fields = dict(type=kind, ticker=ticker, executed_at=datetime(2025, 1, day, 12, tzinfo=timezone.utc))
    if kind in ("BUY", "SELL"):
        fields.update(quantity=D(quantity), price=D(price), total_value=D(quantity) * D(price))
    return Transaction(**{**fields, **kwargs})


@pytest.mark.parametrize("buy,sell,expected", [("100", "50", "-5000"), ("50", "80", "3000")])
def test_closed_profit_persists(buy, sell, expected):
    state = replay([tx(price=buy), tx("SELL", price=sell, day=2)])
    result = valuation(state, {})
    assert result["realized"] == D(expected)
    assert result["total_pnl"] == D(expected)
    assert result["market_value"] == 0


def test_realized_and_unrealized():
    state = replay([tx(), tx("SELL", price="50", day=2), tx(price="100", ticker="OTHER")])
    assert valuation(state, {"OTHER": D("110")})["total_pnl"] == -4000


def test_fifo_partial_and_purchase_sale_fees():
    state = replay([tx(quantity="10", price="100", fees=D("10")),
                    tx(quantity="10", price="200", day=2, fees=D("20")),
                    tx("SELL", quantity="15", price="300", day=3, fees=D("15"))])
    p = state.positions["TEST"]
    assert p.quantity == 5
    assert p.cost == 1010
    assert p.realized == 2465  # 4500 - 15 - (1010 + 1010)
    assert state.total_fees == 45


def test_liquidate_repurchase():
    state = replay([tx(), tx("SELL", price="50", day=2), tx(quantity="2", price="10", day=3)])
    assert state.positions["TEST"].cost == 20
    assert state.realized == -5000


def test_fractional_split_dividend_fee_and_reverse_split():
    transactions = [tx(quantity="0.5", price="100", fees=D("1")),
                    tx("SPLIT", day=2, split_ratio=D("4")),
                    tx("SELL", quantity="1", price="30", day=3, fees=D("1")),
                    tx("DIVIDEND", day=4, total_value=D("10"), fees=D("2")),
                    tx("FEE", day=5, total_value=D("3")),
                    tx("SPLIT", day=6, split_ratio=D("0.1"))]
    state = replay(transactions)
    assert state.positions["TEST"].quantity == D("0.1")
    assert state.positions["TEST"].cost == D("25.5")
    result = valuation(state, {"TEST": D("300")})
    assert result["realized"] == D("3.5")
    assert result["unrealized"] == D("4.5")
    assert result["total_pnl"] == 13
    assert result["fees"] == 7


def test_split_between_purchase_and_complete_sale():
    state = replay([tx(quantity="10", price="100"), tx("SPLIT", day=2, split_ratio=D("4")),
                    tx("SELL", quantity="40", price="30", day=3)])
    assert state.realized == 200
    assert state.positions["TEST"].quantity == 0


def test_multicurrency_fees_converted_once():
    state = replay([tx(quantity="1", price="100", currency="EUR", fx_rate=D("1.1"), fees=D("2")),
                    tx("SELL", quantity="1", price="120", day=2, currency="EUR", fx_rate=D("1.2"), fees=D("1"))])
    assert state.realized == D("30.6")
    assert state.total_fees == D("3.4")


def test_historical_oversell_rejected_even_with_later_purchase():
    with pytest.raises(ValueError, match="exceeds"):
        replay([tx("SELL", day=1), tx(day=2)])


def test_missing_quote_not_zero():
    result = valuation(replay([tx()]), {})
    assert result["market_value"] is None and result["total_pnl"] is None
    assert result["missing"] == ["TEST"]


def test_history_uses_date_holdings_and_raw_split_prices():
    from datetime import date
    txs = [tx(quantity="10", price="100"), tx("SPLIT", day=2, split_ratio=D("2")),
           tx("SELL", quantity="20", price="60", day=3)]
    prices = {"TEST": {date(2025, 1, 1): D("100"), date(2025, 1, 2): D("55"), date(2025, 1, 3): D("60")}}
    series = historical_series(txs, prices, date(2025, 1, 3))
    assert [s["market_value"] for s in series] == [1000, 1100, 0]
    assert [s["total_pnl"] for s in series] == [0, 100, 200]


def test_nonfinite_future_and_missing_fx_rejected():
    with pytest.raises(ValueError):
        tx(price="NaN")
    with pytest.raises(ValueError):
        tx(fx_rate=D("0"))
    with pytest.raises(ValueError, match="explicit"):
        tx(currency="EUR")


def test_cost_conservation_across_repeating_fractional_disposals():
    trades = [tx(quantity="3", price="1", fees=D("0.01")),
              tx("SELL", quantity="1", price="1", day=2),
              tx("SELL", quantity="1", price="1", day=3),
              tx("SELL", quantity="1", price="1", day=4)]
    state = replay(trades)
    assert abs(state.realized - D("-0.01")) < D("1e-35")
    assert state.positions["TEST"].cost == 0


def test_dividend_and_symbol_fee_contribute_without_an_open_lot():
    state = replay([tx("DIVIDEND", total_value=D("10")), tx("FEE", total_value=D("2"), day=2)])
    result = valuation(state, {})
    assert result["total_pnl"] == 8
    assert result["rows"][0]["contribution"] == 8


def test_reinvested_dividend_adds_shares_and_basis_and_counts_income_once():
    dividend = tx("DIVIDEND", day=2, total_value=D("12"), fees=D("2"))
    dividend = Transaction.model_validate({**dividend.model_dump(), "quantity": D("0.1"), "price": D("100")})
    trades = [tx(quantity="1", price="100"), dividend]
    state = replay(trades)
    assert state.positions["TEST"].quantity == D("1.1")
    assert state.positions["TEST"].cost == 110
    assert valuation(state, {"TEST": D("100")})["total_pnl"] == 10
    state = replay(trades + [tx("SELL", day=3, quantity="1.1", price="100")])
    assert state.realized == 0 and state.dividends == 10 and state.total_fees == 2
    assert valuation(state, {})["total_pnl"] == 10


def test_reinvested_dividend_participates_in_splits_and_history():
    from datetime import date
    dividend = tx("DIVIDEND", day=2, total_value=D("10"))
    dividend = Transaction.model_validate({**dividend.model_dump(), "quantity": D("0.1"), "price": D("100")})
    trades = [tx(quantity="1", price="100"), dividend, tx("SPLIT", day=3, split_ratio=D("2"))]
    state = replay(trades)
    assert state.positions["TEST"].quantity == D("2.2")
    assert state.positions["TEST"].cost == 110
    prices = {"TEST": {date(2025, 1, 1): D("100"), date(2025, 1, 2): D("100"), date(2025, 1, 3): D("50")}}
    result = historical_series(trades, prices, date(2025, 1, 3))
    assert [r["market_value"] for r in result] == [100, 110, 110]
    assert [r["total_pnl"] for r in result] == [0, 10, 10]


@pytest.mark.parametrize("quantity,price", [(None, "100"), ("0.1", None), ("-0.1", "100"),
                                          ("0.1", "0"), ("1", "100")])
def test_invalid_reinvested_dividends_are_rejected(quantity, price):
    dividend = tx("DIVIDEND", total_value=D("10"))
    with pytest.raises(ValueError):
        Transaction.model_validate({**dividend.model_dump(), "quantity": quantity, "price": price})
