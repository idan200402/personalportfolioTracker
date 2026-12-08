"""FIFO accounting in USD. No network, UI, database, or LLM dependencies.

Lots keep their total cost rather than rounded per-share cost. Partial disposals
allocate proportionally; the last disposal consumes the exact residual cost.
"""
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from typing import Iterable, Mapping

from models.transaction import LOCAL_TZ, Transaction, TransactionType as T, ZERO


@dataclass
class Lot:
    quantity: Decimal
    cost: Decimal


@dataclass
class Position:
    ticker: str
    lots: deque = field(default_factory=deque)
    realized: Decimal = ZERO
    dividends: Decimal = ZERO
    standalone_fees: Decimal = ZERO
    fees: Decimal = ZERO
    ever_held: bool = False

    @property
    def quantity(self):
        return sum((lot.quantity for lot in self.lots), ZERO)

    @property
    def cost(self):
        return sum((lot.cost for lot in self.lots), ZERO)

    @property
    def average_cost(self):
        return self.cost / self.quantity if self.quantity else ZERO


@dataclass
class Ledger:
    positions: dict[str, Position] = field(default_factory=dict)
    realized: Decimal = ZERO
    dividends: Decimal = ZERO  # Net of dividend fees/withholding recorded as fees.
    standalone_fees: Decimal = ZERO
    total_fees: Decimal = ZERO


def transaction_order(tx):
    # Corporate actions are effective at the start of their execution timestamp.
    return (tx.executed_at, 0 if tx.type == T.SPLIT else 1, tx.created_at, tx.id)


def replay(transactions: Iterable[Transaction], as_of: datetime | None = None) -> Ledger:
    """Long-only, pooled FIFO per ticker across brokers. Reject historical oversells."""
    state = Ledger()
    with localcontext() as ctx:
        ctx.prec = 40
        for tx in sorted(transactions, key=transaction_order):
            if as_of is not None and tx.executed_at > as_of:
                continue
            p = state.positions.setdefault(tx.ticker, Position(tx.ticker)) if tx.ticker else None
            fee, gross = tx.fees * tx.fx_rate, tx.total_value * tx.fx_rate
            state.total_fees += fee
            if p:
                p.fees += fee
            if tx.type == T.BUY:
                p.ever_held = True
                p.lots.append(Lot(tx.quantity, gross + fee))
            elif tx.type == T.SELL:
                if tx.quantity > p.quantity:
                    raise ValueError(f"{tx.ticker}: sale of {tx.quantity} exceeds {p.quantity} shares at {tx.executed_at.isoformat()}")
                remaining, cost = tx.quantity, ZERO
                while remaining:
                    lot = p.lots[0]
                    used = min(remaining, lot.quantity)
                    allocated = lot.cost if used == lot.quantity else lot.cost * used / lot.quantity
                    cost += allocated
                    lot.quantity -= used
                    lot.cost -= allocated
                    remaining -= used
                    if lot.quantity == 0:
                        p.lots.popleft()
                gain = gross - fee - cost
                p.realized += gain
                state.realized += gain
            elif tx.type == T.SPLIT:
                for lot in p.lots:
                    lot.quantity *= tx.split_ratio
            elif tx.type == T.DIVIDEND:
                state.dividends += gross - fee
                p.dividends += gross - fee
                if tx.quantity is not None:
                    p.ever_held = True
                    p.lots.append(Lot(tx.quantity, gross - fee))
            elif tx.type == T.FEE:
                state.standalone_fees += gross
                state.total_fees += gross
                if p:
                    p.standalone_fees += gross
                    p.fees += gross
    return state


def valuation(state: Ledger, prices_usd: Mapping[str, Decimal | None]) -> dict:
    rows, missing = [], []
    for symbol, p in state.positions.items():
        if not p.ever_held and not p.dividends and not p.fees:
            continue
        price = prices_usd.get(symbol) if p.quantity else None
        value = p.quantity * price if price is not None else (ZERO if not p.quantity else None)
        unrealized = value - p.cost if value is not None else None
        if p.quantity and price is None:
            missing.append(symbol)
        rows.append(dict(ticker=symbol, ever_held=p.ever_held, quantity=p.quantity, average_cost=p.average_cost,
                         price_usd=price, cost_basis=p.cost, market_value=value,
                         unrealized=unrealized,
                         unrealized_pct=unrealized / p.cost * 100 if unrealized is not None and p.cost else None,
                         realized=p.realized, dividends=p.dividends, fees=p.fees,
                         contribution=p.realized + unrealized + p.dividends - p.standalone_fees if unrealized is not None else None))
    complete = not missing
    value = sum((r["market_value"] for r in rows if r["market_value"] is not None), ZERO) if complete else None
    unrealized = sum((r["unrealized"] for r in rows if r["unrealized"] is not None), ZERO) if complete else None
    for row in rows:
        row["allocation_pct"] = row["market_value"] / value * 100 if value and row["market_value"] is not None else None
    return dict(rows=rows, missing=missing, market_value=value, realized=state.realized,
                unrealized=unrealized, dividends=state.dividends, fees=state.total_fees,
                total_pnl=state.realized + unrealized + state.dividends - state.standalone_fees if complete else None)


def historical_series(transactions, prices: Mapping[str, Mapping[date, Decimal]], end: date):
    """End-of-day Jerusalem holdings × unadjusted prices; no look-ahead filling.

    Carry a previously known close over holidays/weekends. Gaps before the first
    available close remain unknown, so aggregate values remain unavailable.
    """
    txs = sorted(transactions, key=transaction_order)
    if not txs:
        return []
    day = txs[0].executed_at.astimezone(LOCAL_TZ).date()
    known, result = {}, []
    indexes = {ticker: iter(sorted(series.items())) for ticker, series in prices.items()}
    upcoming = {ticker: next(it, None) for ticker, it in indexes.items()}
    while day <= end:
        for ticker, it in indexes.items():
            item = upcoming[ticker]
            while item is not None and item[0] <= day:
                known[ticker] = item[1]
                item = next(it, None)
            upcoming[ticker] = item
        # Do not carry a pre-split raw quote into the new share basis on a gap day.
        day_end = datetime.combine(day, time.max, LOCAL_TZ)
        for tx in txs:
            if tx.type == T.SPLIT and tx.executed_at.astimezone(LOCAL_TZ).date() == day and day not in prices.get(tx.ticker, {}):
                if tx.ticker in known:
                    known[tx.ticker] /= tx.split_ratio
        metrics = valuation(replay(txs, day_end), known)
        result.append(dict(date=day, market_value=metrics["market_value"], realized=metrics["realized"],
                           unrealized=metrics["unrealized"], total_pnl=metrics["total_pnl"]))
        day += timedelta(days=1)
    return result
