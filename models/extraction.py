from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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
    total_value: str | None = None
    fees: str | None = None
    currency: str | None = None
    fx_rate: str | None = None
    split_ratio: str | None = None
    broker: str | None = None
    broker_reference: str | None = None
    execution_status: Literal["executed", "pending", "cancelled", "rejected", "unknown"] = Field(default_factory=lambda: "unknown")
    notes: str | None = None


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transactions: list[DraftTransaction]
    questions: list[str]
