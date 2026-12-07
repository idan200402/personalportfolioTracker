from datetime import date, datetime, time
from decimal import Decimal

import pandas as pd
import plotly.express as px
import streamlit as st

from models.transaction import LOCAL_TZ
from services.market_data import MarketDataService
from services.portfolio import historical_series, replay, valuation
from ui.common import display_frame, money


def load_context(repo, force=False):
    transactions = repo.list_transactions()
    state = replay(transactions)
    market = MarketDataService(repo)
    fingerprint = tuple((t.id, t.modified_at.isoformat()) for t in transactions)
    if force or st.session_state.get("market_fingerprint") != fingerprint:
        starts = {}
        for tx in transactions:
            if tx.ticker:
                d = tx.executed_at.astimezone(LOCAL_TZ).date()
                starts[tx.ticker] = min(starts.get(tx.ticker, d), d)
        with st.spinner("Loading market prices and local history cache…"):
            quotes, quote_errors = market.quotes([s for s, p in state.positions.items() if p.quantity])
            histories, history_errors = market.histories(starts, force=force)
        st.session_state.market_snapshot = quotes, histories, quote_errors + history_errors
        st.session_state.market_fingerprint = fingerprint
    quotes, histories, errors = st.session_state.market_snapshot
    errors = list(errors)
    split_issues, blocked = [], set()
    for ticker, history in histories.items():
        for split_day, ratio in history.splits.items():
            effective = datetime.combine(date.fromisoformat(split_day), time.min, LOCAL_TZ)
            previous = replay([t for t in transactions if t.executed_at < effective]).positions.get(ticker)
            ledger_ratio = Decimal(1)
            for t in transactions:
                if t.ticker == ticker and t.type == "SPLIT" and t.executed_at.astimezone(LOCAL_TZ).date().isoformat() == split_day:
                    ledger_ratio *= t.split_ratio
            if previous and previous.quantity and ledger_ratio != Decimal(ratio):
                blocked.add(ticker)
                split_issues.append(f"{ticker}: provider reports a {ratio}:1 split on {split_day}, ledger ratio is {ledger_ratio}:1. Review and record/correct the SPLIT in Transaction History. Its valuation and historical charts are withheld until reconciled.")
    prices = {}
    for ticker, quote in quotes.items():
        rate = market.fx(quote.currency, date.fromisoformat(quote.session_date))
        if rate is None:
            errors.append(f"{ticker}: provide {quote.currency}→USD FX for {quote.session_date} in Settings to value this quote.")
        elif ticker not in blocked:
            prices[ticker] = Decimal(quote.price) * rate
    return dict(repo=repo, market=market, transactions=transactions, state=state, quotes=quotes,
                histories=histories, errors=errors, split_issues=split_issues, metrics=valuation(state, prices))


def price_status(ctx):
    for error in ctx["errors"]:
        st.warning(error)
    for error in ctx["split_issues"]:
        st.error(error)
    with st.expander("Price sources, dates and freshness", expanded=bool(ctx["errors"])):
        rows = []
        for q in ctx["quotes"].values():
            rows.append(dict(Ticker=q.ticker, Price=q.price, Currency=q.currency, Session_date=q.session_date,
                             Retrieved_at=q.fetched_at, Source="Cached · may be stale" if q.cached else "Yahoo Finance",
                             Quote_type=q.session))
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        else:
            st.caption("No current price data. Empty portfolios require no quotes.")
        st.caption("Quotes are not guaranteed real time. Daily bars can reflect an unfinished session. Weekends/holidays use the latest available session; inspect its date. No OpenAI calls occur here.")


def cards(metrics):
    names = [("Current holdings value", "market_value"), ("Realized P&L", "realized"),
             ("Unrealized P&L", "unrealized"), ("Total lifetime P&L", "total_pnl"),
             ("Net dividend income", "dividends"), ("Total fees", "fees")]
    for col, (label, key) in zip(st.columns(3) + st.columns(3), names):
        value = metrics[key]
        delta = f"{value:+,.2f} USD" if key in ("realized", "unrealized", "total_pnl") and value is not None else None
        col.metric(label, money(value), delta=delta, border=True)


def positions_table(ctx, closed=False):
    rows = [r for r in ctx["metrics"]["rows"] if r["ever_held"] and (r["quantity"] == 0) == closed]
    if not rows:
        st.info("No closed positions yet." if closed else "No open positions. Add a transaction in Transaction History or AI Transaction Entry.")
        return
    if closed:
        fields = ["ticker", "realized", "dividends", "fees", "contribution"]
    else:
        fields = ["ticker", "quantity", "average_cost", "price_usd", "cost_basis", "market_value", "unrealized", "unrealized_pct", "realized", "allocation_pct"]
    frame = display_frame([{k: r[k] for k in fields} for r in rows])
    if not closed:
        changes = []
        for row in rows:
            q = ctx["quotes"].get(row["ticker"])
            changes.append(float((Decimal(q.price) / Decimal(q.previous_close) - 1) * 100) if q and q.previous_close and Decimal(q.previous_close) else None)
        frame["daily_change_pct"] = changes
    st.dataframe(frame, hide_index=True, width="stretch", column_config={
        "average_cost": st.column_config.NumberColumn("Average cost · USD", format="%.4f"),
        "price_usd": st.column_config.NumberColumn("Market price · USD", format="%.4f"),
        "unrealized_pct": st.column_config.NumberColumn("Unrealized % / remaining cost", format="%.2f%%"),
        "daily_change_pct": st.column_config.NumberColumn("Daily price change · local currency", format="%.2f%%"),
        "allocation_pct": st.column_config.NumberColumn("Allocation %", format="%.2f%%")})
    st.caption("USD reporting. Average acquisition cost includes buy fees and execution FX. Unrealized % uses remaining cost basis. FIFO is pooled across brokers. Closed positions means currently zero shares; repurchased tickers return to Open Positions with lifetime realized P&L intact.")


def charts(ctx):
    rows = ctx["metrics"]["rows"]
    held = [r for r in rows if r["quantity"] and r["market_value"] is not None]
    left, right = st.columns(2)
    if held and not ctx["metrics"]["missing"]:
        left.plotly_chart(px.pie(display_frame(held), values="market_value", names="ticker", hole=0.55, title="Current allocation"), width="stretch")
    contribution = [r for r in rows if r["contribution"] is not None]
    if contribution:
        frame = display_frame(contribution)
        frame["sign"] = frame.contribution.apply(lambda v: "Profit" if v >= 0 else "Loss")
        right.plotly_chart(px.bar(frame, x="ticker", y="contribution", color="sign", title="Lifetime P&L contribution by stock · USD",
                                 color_discrete_map={"Profit": "#21866B", "Loss": "#C84C52"}), width="stretch")
    if not ctx["transactions"]:
        return
    if ctx["split_issues"]:
        st.info("Reconcile split warnings before displaying historical valuations.")
        return
    historical_prices, fx_gaps = {}, []
    for ticker, history in ctx["histories"].items():
        series = {}
        for day, value in history.prices.items():
            rate = ctx["market"].fx(history.currency, date.fromisoformat(day))
            if rate is not None:
                series[date.fromisoformat(day)] = Decimal(value) * rate
            else:
                fx_gaps.append(history.currency)
        historical_prices[ticker] = series
    if fx_gaps:
        st.warning("Historical valuation withheld: missing dated USD FX for " + ", ".join(sorted(set(fx_gaps))) + ". Add daily rates in Settings. Transaction FX is never reused as a current/historical quote FX.")
        return
    series = historical_series(ctx["transactions"], historical_prices, datetime.now(LOCAL_TZ).date())
    if series:
        frame = display_frame(series)
        for title, key in [("Historical holdings market value", "market_value"), ("Cumulative realized P&L", "realized"),
                           ("Historical unrealized P&L", "unrealized"), ("Historical total P&L", "total_pnl")]:
            fig = px.line(frame, x="date", y=key, title=title + " · USD")
            fig.update_traces(connectgaps=False, line_color="#21756A")
            st.plotly_chart(fig, width="stretch")
        st.caption("End-of-day transaction reconstruction. Historical prices are unadjusted for splits and dividends; explicit ledger splits are applied once. Prior closes carry over non-trading days; missing initial prices leave gaps. No deposits, withdrawals or cash balances are modeled, so no portfolio return percentage is claimed.")
