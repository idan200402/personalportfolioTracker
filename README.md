# Portfolio Ledger

A local Streamlit portfolio tracker for stocks and ETFs. SQLite stores an auditable transaction ledger; deterministic Python/Decimal FIFO accounting retains realized gains and losses after positions close. OpenAI is optional and used only for explicitly requested transaction extraction.

## Run on Windows

Requires **Python 3.11 or newer** (tested with Python 3.13). From PowerShell in this project:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\launch.bat
```

The existing project virtual environment can be reused; skip its creation if it works. If `py` is unavailable, use the installed Python executable to create the environment. Activating the environment is unnecessary.

`requirements-lock.txt` records the tested Windows/Python 3.13 environment. Use `-r requirements-lock.txt` instead of `-r requirements.txt` for those exact versions.

Open **http://127.0.0.1:8501**. The app binds to localhost and disables Streamlit usage telemetry. Stop it with Ctrl+C in its terminal. You can also launch with:

```powershell
.\.venv\Scripts\python.exe main.py
# or
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

For a desktop icon, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\create_desktop_shortcut.ps1` once. Double-click **Portfolio Ledger** on the desktop to start the server in the background and open your browser. An already running server on port 8501 is reused. Closing the browser leaves the local server running; stop its project Python process in Task Manager when needed. Recreate the shortcut if you move the project folder.

Optional AI setup:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set `OPENAI_API_KEY=your-key` and reload the page. The local `.env` is reread on each application run and overrides an older key in the running process. The dashboard, accounting, manual entry, CSV and backups work without a key. AI extraction uses **gpt-5.4 with medium reasoning**, including for screenshots and follow-up corrections. This favors recognition and instruction following over the mini model's lower cost and latency; the request timeout is 120 seconds. The active model is shown on AI Transaction Entry and in Settings. No paid API request is made automatically on launch or refresh. Authentication failures, missing model access, exhausted quota and network failures show distinct messages without displaying the key.

## Daily workflow

1. **Overview:** holdings value, realized/unrealized/lifetime P&L, net dividends, total fees, allocation, per-stock contribution and four historical charts. Price dates, retrieval times and cache fallback are visible.
2. **Open Positions:** sortable quantities, USD average costs, price, basis, values, P&L, unrealized return, lifetime realized P&L, daily local-currency price change and allocation.
3. **Closed Positions:** currently closed securities and their permanent lifetime realized results. A repurchased ticker returns to Open Positions and keeps its earlier realized results.
4. **Transaction History:** manual entry, CSV import/export, individual corrections/deletions and before/after audit history.
5. **AI Transaction Entry:** English/Hebrew chat, uploaded images and clipboard screenshot paste. The composer stays pinned at the bottom while scrolling, opening panels or toggling options. Reply to feedback with corrections; the draft and confirmation preview update automatically. Manual table editing remains optional.
6. **Settings:** dated quote FX rates, database backup/restore, configuration status and accounting conventions.

Market prices refresh on a new browser session, ledger change, or **Refresh market data**. Historical data refreshes at most once per UTC date unless forced or the requested history extends earlier. Network failures use persistent cached prices when available and show warnings. Unknown prices leave aggregate market value and P&L unavailable; they never become zero. Daily bars can be delayed or intraday, and are not guaranteed real time. Check the displayed session date, particularly outside trading hours.

**Appearance:** dark mode is the default. Open the top-right app menu and use its appearance control to choose Light, Dark, or the system setting. Both palettes cover navigation, tables, editors, metric cards, charts and the screenshot paste box. A previously saved browser appearance can override the default; select Dark in the menu if needed. If upgrading an already running instance, restart with `launch.bat` and reload the browser to load the new theme configuration.

New tickers are validated as stocks/ETFs through market data before saving. This first validation requires network access; previously validated symbols are cached. Provider outages can therefore block saving a new symbol until validation is possible. There are no OpenAI calls in this validation.

### Manual and CSV entry

Enter execution facts from your broker. Trade **gross total** is quantity × execution price, **excluding fees**. Dividend total is gross income; its fees can include explicitly recorded withholding. Dividends default to reinvestment in the same stock: enter either the additional share quantity or the reinvestment price, and the other is derived from income after fees. Uncheck reinvestment when the broker records a separate BUY or the dividend stays in cash. A standalone fee uses `total_value` with `fees=0`. Splits use only `split_ratio`, with zero gross amount and fees.

Every batch opens an editable preview. Uncheck **Keep** to remove a row, acknowledge possible duplicates, confirm its facts, then press **Confirm and save**. Validation and ledger replay run before the atomic SQLite insert. A saved batch token cannot be replayed into a second insert. Legitimate identical trades can be saved after reviewing the duplicate warning; colliding transaction IDs cannot.

CSV export includes all ledger fields and exact decimal text. A minimal trade CSV is:

```csv
type,ticker,executed_at,quantity,price,total_value,fees,currency,fx_rate,broker
BUY,MSFT,2025-01-02T15:30:00+02:00,10,100,1000,0,USD,1,Blink
SELL,MSFT,2025-01-03T16:00:00+02:00,10,50,500,0,USD,1,Blink
```

Use ISO 8601 timestamps. Naive timestamps are interpreted in Asia/Jerusalem. Optional fields can be omitted; blank quantity/price/split-ratio fields become null. IDs/timestamps in exported CSV are preserved on import. Importing an export into the same ledger flags duplicates and rejects reused IDs; restore an actual backup when replacing the ledger. Spreadsheet formula prefixes in text fields are escaped on export and reversed by this importer.

Corrections preserve transaction ID and creation time, update modification time, and retain the prior JSON in the audit table. Deletes retain the complete original record in the audit table. Corrections and deletions that would create a historical oversell are rejected. To remove a chain of dependent trades, remove the later sales first. Simultaneous stale edits are rejected rather than overwriting another change.

### AI and screenshots

Example: `On December 3, 2026 I bought 10 shares of MSFT at $480 and sold 5 shares of ASTS at $65 through Blink. Both were in USD and each had $0 fees.`

Type in the bottom chat input and press Send, or use **Send screenshots** after reviewing uploaded images. Messages and feedback remain visible throughout the current browser session, including after option changes and saving. Replies such as `the second row is a sale`, `remove the last row` or answers to clarification questions update the current unsaved batch. Follow-ups include this batch's conversation, its latest edited draft, import options and the previously reviewed screenshots. A valid batch opens its confirmation preview automatically; you must still explicitly confirm before anything is saved. You can also request dividend option changes in chat. Toggling options never makes an AI request by itself.

**New chat / start over** clears the active conversation, draft and attachment selection. Saving completes that batch, retains the visible conversation, and starts a fresh context for the next message so earlier saved transactions are not extracted again. Chat transcripts are session-only; saved transactions retain their original input and processed screenshot references as before.

The Responses API returns a predefined Pydantic extraction schema. **Blank or omitted fees default to 0 and blank or omitted currency defaults to USD**, including when an extraction table cell is cleared. Explicit fees and currencies are preserved; non-USD rows still require execution FX. For BUY/SELL drafts, any two of quantity, unit price and gross total are enough: local Decimal arithmetic derives the missing value, excluding fees. A rounded average price cannot supply an exact missing quantity, and conflicting supplied values still require correction. Other missing financial facts remain null and require clarification. The model cannot insert records or calculate authoritative portfolio results. Company names produce candidate symbols; ambiguous classes such as GOOG/GOOGL require a choice. The final ticker is market-validated. Relative dates use the current Asia/Jerusalem datetime supplied with the request.

**Automatically reinvest dividends in the same stock** is enabled by default in AI entry. Actual reinvestment quantity or price is used when supplied. If a screenshot has only the dividend amount, enable **Estimate missing dividend reinvestment details using that day's closing price** to derive fractional shares from that exact date's historical close. Estimates are labeled prominently in the confirmation preview and saved notes. No current price, neighboring trading day or invented execution price is substituted when that close is unavailable, and quote/dividend currencies must match. Leave the estimate option off to require actual broker reinvestment details. Disable automatic reinvestment when separate broker BUY rows already record the shares, to avoid counting them twice. Existing saved cash dividends remain unchanged.

For screenshot histories, local code first looks for a unique same-stock reinvestment BUY already present in the batch or ledger within seven calendar days. Its cost must fit the net dividend, with a remainder within the displayed fractional-share increment and at most 0.10 currency unit. A match keeps the actual dividend and purchase as separate dated records, adds shares only through the BUY, and notes any cash remainder. Multiple possible matches require clarification. Larger unrelated purchases are not matched; disabling automatic reinvestment remains available for other broker workflows.

Broker transaction-history tables with completed cash movements count as execution evidence; deposits, withdrawals and cash balances are excluded. Empty fee columns use 0. For screenshot prices identified as rounded averages, a discrepancy explained by the displayed price precision is reconciled by deriving the unit price from gross amount / shares. If the model leaves precision unknown, the same bounded check applies to prices displayed with two or more decimal places. The original average is retained in notes; larger discrepancies, unknown coarse prices and explicitly exact execution prices still require correction. Validation feedback identifies the row and ticker with a plain explanation, without Pydantic internals or source payloads. The model must not invent reinvestment BUY rows or guess ambiguous cells; missing reinvestment details require actual facts or an authorized closing-price estimate.

Hebrew screenshots use the second column from the left for fees and the leftmost column for cash balance. Extraction returns the raw fee-cell text and optional balance as temporary alignment evidence. A visibly blank fee cell enforces zero fees; a signed expense such as `-1.50` becomes a positive fee of `1.50`. A nonzero extracted fee equal to the cash balance is flagged for clarification. These evidence fields are discarded before ledger storage. An explicit user fee correction supersedes the old image evidence.

`All my shares` is resolved by local ledger replay **at the execution timestamp**, including earlier draft transactions and splits. Later purchases do not increase the quantity available for that earlier sale. This resolved quantity is shown before confirmation. FIFO is pooled by ticker across brokers; this app does not model separate broker subaccounts.

Upload up to 10 PNG/JPEG/WebP screenshots, or expand the screenshot section, click the paste area and press Ctrl+V. Paste is browser-dependent; file upload remains available. Before extraction, crop with pixel coordinates and black out private regions using `x,y,width,height; ...` rectangles. A preview shows the exact processed image to be sent. Originals are not saved; only processed PNGs are retained in `data/screenshots/` after extraction. Crop/redaction removes original image metadata. Recheck the preview before authorizing transmission.

Pending, cancelled and rejected orders never become ledger records. Unknown execution status requires clarification. Multiple transactions and overlapping screenshot histories are supported. Duplicate checks compare IDs, broker references and matching trade details on the same local date; they warn rather than assume that identical trades are illegitimate.

Execution status is intentionally not editable in the final ledger preview: only a validated executed draft can reach it. Edit the extraction draft to confirm status when the source is unclear. Extraction can still make mistakes; the editable final preview and explicit confirmation are mandatory.

### Accounting and splits

FIFO is isolated in `services/portfolio.py`. Each open lot carries an exact remaining quantity and total acquisition cost. Partial sales consume the oldest lots proportionally; final consumption takes the full residual cost. Decimal arithmetic uses 40 digits during ledger replay; UI/chart conversion to floats does not affect stored accounting. Amounts are rounded for display only. Broker gross totals can differ from quantity × price by up to 0.01 currency unit for rounding.

```text
Buy cost = gross purchase value + buy fees
Realized P&L = gross sale proceeds - sell fees - FIFO cost consumed
Unrealized P&L = current open holdings value - remaining FIFO cost
Net dividend income = gross dividends - dividend fees/withholding
Reinvested dividend shares = net dividend income / reinvestment price
Reinvested dividend cost basis added = net dividend income (converted to USD)
Total lifetime P&L = realized + unrealized + net dividends - standalone fees
```

**Total fees is informational and is not subtracted again.** Purchase fees in unsold lots remain in basis. A $10,000 investment sold for $5,000 leaves a permanent $5,000 realized loss; adding a separate $1,000 unrealized gain yields lifetime P&L of -$4,000.

A reinvested DIVIDEND keeps gross income and fees on the dividend record and uses its `quantity` and `price` for the added shares. It creates a FIFO lot in the same ticker with net income as its cost. Income is counted once; later sales consume this lot normally, and subsequent splits adjust its shares. Cash dividends have no quantity or price. These records round-trip through CSV, backup and restore without a database migration.

Record every stock split as an explicit **SPLIT** transaction on its effective date, before trades that use the new share count. Set ratio to **new shares / old shares**: `4` for 4-for-1, `0.1` for a 1-for-10 reverse split. Each lot's quantity changes, while its total cost remains unchanged. Example: buy 10 × $100, split 4-for-1, sell 40 × $30 → realized profit $200. Fractional shares and reverse splits are supported. Cash-in-lieu is not synthesized; record the broker's actual fractional disposal separately.

Yahoo's `Close` remains split-adjusted even when `auto_adjust=False`. The provider reverses all subsequent provider-reported splits to reconstruct historical prices in the share units of each date. Historical valuation then applies **ledger splits once**. Dividend-adjusted `Adj Close` is never used. Historical fetching always extends through today so splits after an old chart date are also reversed.

Provider-reported splits affecting an existing holding are compared to recorded split ratios. Missing/mismatched actions produce warnings and withhold affected current valuations and historical charts until corrected in Transaction History. Corporate actions are never silently inserted. Record a split first if a sale in the new units would otherwise exceed recorded holdings. Provider history itself may be incomplete; verify corporate actions against broker records.

Date-only transactions use midnight in Asia/Jerusalem and retain `time_precision=date`. Same-timestamp splits precede trades; other transactions use creation order then ID. Enter actual execution times to disambiguate same-day purchases and sales, especially if submitted out of order. Historical charts reconstruct end-of-day Jerusalem holdings against source trading-session dates, carry prior closes across holidays/weekends, and leave initial missing prices as gaps. They exclude cash balances and sale proceeds held in cash; the value chart shows securities held on each date, not account equity.

### Currencies and returns

USD is the reporting currency. Every non-USD transaction requires an explicit positive execution FX rate expressed as **USD per 1 unit of transaction currency**. Both its gross amount and fees use that rate. Market quote conversions require a separate dated FX rate in Settings for the exact quote session date. Historical foreign-price charts require rates on every cached price date; charts are withheld while those rates are missing. This deliberate manual FX workflow avoids silently using today's or a trade's FX for another date. GBP pence and Israeli agorot quotes are normalized to GBP and ILS respectively.

Unrealized position return uses remaining acquisition cost as its denominator. Daily change is price change in quote currency, before FX. There is **no claimed overall portfolio return percentage**, time-weighted return, money-weighted return, or cash-flow-adjusted return because deposits, withdrawals and cash are not tracked. The application does not track short positions, margin, derivatives, transfers, tax-lot elections or broker-specific tax rules.

## Local data and security

- `data/portfolio.sqlite3`: transactions, schema version, audit snapshots, idempotency tokens, validated security metadata, prices, split history and dated quote FX. Positions are always derived from transactions.
- `data/screenshots/`: processed screenshots referenced by extracted transactions. Delete these local files yourself when no longer required; their references remain in history.
- `.env`: local API key. `.env`, SQLite, data, screenshots and caches are ignored by Git. SQLite and screenshots are not encrypted at rest; protect the local Windows account and backups.
- Only Yahoo/yfinance market-data requests and explicitly initiated OpenAI extraction leave the application. SQLite, full ledger, audit and full portfolio history are never uploaded. No tools/agents are provided to the extraction model. Input text/images are treated as untrusted data, SQL values are parameterized, and UI text is escaped by Streamlit.

Download a consistent SQLite backup in Settings. Restore validates SQLite integrity, schema version, Pydantic records and complete ledger replay before replacing the live database. A pre-restore backup is kept under `data/backups/`; restore also adds an audit event. A restore intentionally restores that snapshot's audit/cache/token history along with transactions. Copy `data/screenshots/` separately if you also want image files; database backups retain references but do not embed the images. To recover from a database that cannot load, stop the app, preserve the damaged file, and copy a known-good backup to `data/portfolio.sqlite3` before restarting.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

Tests use temporary SQLite files, mocked market providers and mocked Responses API results. They cover gains/losses after liquidation, FIFO, fractional lots, buy/sell/dividend/standalone fees, FX, forward/reverse splits between purchase and sale, repurchase, historical reconstruction, oversell rejection, correcting history, audit/rollback/idempotency, restart persistence, backup/restore, CSV, duplicate detection, multi-transaction text/vision responses, missing facts, clarification context, local all-shares resolution, image preparation, stale-price fallback, API-free pages and explicit confirmation before saving. Tests make no paid AI or live market requests. Model recognition quality and Yahoo availability require user verification with real inputs.

## Structure

```text
app.py / main.py / launch.bat    App, launcher, Windows command
pages/                          Six application pages
ui/                             Shared views, confirmation, local clipboard component
models/                         Strict ledger and nullable AI extraction schemas
database/                       SQLite schema v1, atomic operations, audit, CSV, backups
services/portfolio.py            Pure FIFO replay, valuation and historical reconstruction
services/market_data.py          Provider protocol, yfinance adapter and persistent cache
services/ai_parser.py            Explicit Responses API structured extraction
services/entry.py                Local draft validation and duplicate detection
services/screenshots.py          Local crop/redaction and metadata removal
tests/                          Accounting, database, mocked integrations and UI tests
data/                           Local private data, created on demand
```

The schema is versioned at v1; unknown backup/database versions are rejected. Future schema changes should be explicit migrations with an automatic backup. Alternative cost-basis methods can replace the pure FIFO replay without giving the AI authority over calculations.

API references: [Responses structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses), [yfinance PriceHistory](https://ranaroussi.github.io/yfinance/reference/yfinance.price_history.html), [Streamlit configuration](https://docs.streamlit.io/develop/api-reference/configuration/config.toml).
