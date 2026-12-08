from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

LOCAL_TZ = ZoneInfo("Asia/Jerusalem")
ZERO = Decimal("0")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TransactionType(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"
    SPLIT = "SPLIT"
    FEE = "FEE"


class Transaction(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)

    id: str = Field(default_factory=lambda: str(uuid4()))
    ticker: str | None = None
    company_name: str = ""
    exchange: str = ""
    type: TransactionType
    executed_at: datetime
    time_precision: str = Field(default="time", pattern="^(date|time)$")
    quantity: Decimal | None = None
    price: Decimal | None = None
    total_value: Decimal = ZERO  # Gross value, excluding fees; DIVIDEND is gross income.
    fees: Decimal = ZERO
    currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    fx_rate: Decimal = Decimal("1")  # USD per unit of transaction currency.
    split_ratio: Decimal | None = None  # New shares per old share, e.g. 4 or 0.1.
    broker: str = ""
    broker_reference: str = ""
    source: str = Field(default="manual", pattern="^(manual|natural_language|screenshot|csv)$")
    original_input: str = ""
    notes: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    modified_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="before")
    @classmethod
    def require_explicit_fx(cls, data):
        if isinstance(data, dict) and data.get("currency", "USD") != "USD" and "fx_rate" not in data:
            raise ValueError("Non-USD transactions require an explicit execution-date FX rate")
        return data

    @field_validator("ticker", mode="before")
    @classmethod
    def normalize_ticker(cls, value):
        if value is None or not str(value).strip():
            return None
        value = str(value).strip().upper()
        import re
        if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]{0,24}", value):
            raise ValueError("Invalid ticker format")
        return value

    @field_validator("executed_at", "created_at", "modified_at")
    @classmethod
    def aware_time(cls, value):
        if value.tzinfo is None:
            value = value.replace(tzinfo=LOCAL_TZ)
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def valid_financial_fields(self):
        if self.executed_at > utc_now():
            raise ValueError("Executed transactions cannot be in the future")
        if self.type != TransactionType.FEE and not self.ticker:
            raise ValueError("Ticker is required")
        if self.total_value < 0 or self.fees < 0 or self.fx_rate <= 0:
            raise ValueError("Amounts and fees must be nonnegative; FX must be positive")
        if self.currency == "USD" and self.fx_rate != 1:
            raise ValueError("USD transactions require FX = 1")
        if self.type in (TransactionType.BUY, TransactionType.SELL):
            if self.quantity is None or self.quantity <= 0 or self.price is None or self.price < 0:
                raise ValueError("Trades require positive quantity and nonnegative execution price")
            if abs(self.total_value - self.quantity * self.price) > Decimal("0.01"):
                raise ValueError("Gross total must equal quantity × execution price (within 0.01)")
            if self.split_ratio is not None:
                raise ValueError("Split ratio is only valid on SPLIT")
        elif self.type == TransactionType.SPLIT:
            if self.split_ratio is None or self.split_ratio <= 0 or self.split_ratio == 1:
                raise ValueError("SPLIT requires a positive new/old ratio other than 1")
            if self.quantity is not None or self.price is not None or self.total_value or self.fees:
                raise ValueError("Splits change share count only; record cash-in-lieu separately")
        elif self.type == TransactionType.DIVIDEND:
            if self.split_ratio is not None:
                raise ValueError("Split ratio is only valid on SPLIT")
            if self.quantity is not None or self.price is not None:
                if (self.quantity is None or self.quantity <= 0
                        or self.price is None or self.price <= 0):
                    raise ValueError("Reinvested dividends require positive share quantity and reinvestment price")
                net = self.total_value - self.fees
                if net <= 0 or abs(net - self.quantity * self.price) > Decimal("0.01"):
                    raise ValueError("Reinvested shares times price must equal dividend income after fees (within 0.01)")
        else:
            if self.quantity is not None or self.price is not None or self.split_ratio is not None:
                raise ValueError("FEE uses total_value, without quantity, price or split ratio")
            if self.type == TransactionType.FEE and self.fees:
                raise ValueError("Standalone fee amount goes in total_value; fees must be zero")
        return self
