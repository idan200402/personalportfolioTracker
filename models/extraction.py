from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DraftTransaction(BaseModel):
    """Nullable source facts; deliberately less strict than a confirmed ledger record."""
    model_config = ConfigDict(extra="forbid")
    ticker: str | None = None
    ticker_candidates: list[str] = Field(default_factory=list)
    company_name: str | None = None
    exchange: str | None = None
    type: Literal["BUY", "SELL", "DIVIDEND", "SPLIT", "FEE"] | None = None
    executed_at: str | None = None
    time_precision: Literal["date", "time"] = Field(default_factory=lambda: "date")
    quantity: str | None = None
    quantity_mode: Literal["exact", "all"] = Field(default_factory=lambda: "exact")
    price: str | None = None
    price_is_rounded: bool | None = Field(default=None,
        description="True for a displayed rounded average price, false only for an explicitly exact execution price, null when unknown. Preserve the displayed decimal places in price.")
    total_value: str | None = None
    fees: str | None = Field(default_factory=lambda: "0")
    fees_cell_text: str | None = Field(default=None,
        description="Exact text in the screenshot's FEES column only. Return an empty string for a visibly blank fee cell, null if no fee column is visible. Never copy the cash balance into this cell.")
    cash_balance_after: str | None = Field(default=None,
        description="Cash balance shown on this screenshot row, solely to detect column confusion. This is never a fee or a transaction and is not stored in the ledger.")
    currency: str | None = Field(default_factory=lambda: "USD")
    fx_rate: str | None = None
    split_ratio: str | None = None
    broker: str | None = None
    broker_reference: str | None = None
    execution_status: Literal["executed", "pending", "cancelled", "rejected", "unknown"] = Field(default_factory=lambda: "unknown")
    notes: str | None = None

    @field_validator("fees", "currency", mode="before")
    @classmethod
    def apply_import_defaults(cls, value, info):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "0" if info.field_name == "fees" else "USD"
        return value.strip().upper() if info.field_name == "currency" and isinstance(value, str) else value

    @model_validator(mode="after")
    def honor_visible_fee_cell(self):
        if self.fees_cell_text is not None:
            raw = self.fees_cell_text.strip()
            if raw in ("", "-", "–", "—"):
                self.fees = "0"
            else:
                # Broker fee columns can show expenses as signed cash deductions.
                cleaned = raw.replace(",", "").replace("−", "-").replace("$", "").strip()
                cleaned = cleaned.removeprefix("USD").removesuffix("USD").strip()
                if cleaned.startswith("(") and cleaned.endswith(")"):
                    cleaned = "-" + cleaned[1:-1]
                try:
                    amount = Decimal(cleaned)
                    self.fees = str(abs(amount)) if amount.is_finite() else cleaned
                except InvalidOperation:
                    self.fees = raw  # Local row validation asks for an unreadable fee.
        return self


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transactions: list[DraftTransaction]
    questions: list[str]
    reply: str = Field(default_factory=str)
    reinvest_dividends: bool | None = None
    estimate_dividends: bool | None = None
