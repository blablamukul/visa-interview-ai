from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True, slots=True)
class NormalizedAmount:
    amount: int
    currency: str

    @property
    def display_value(self) -> str:
        return format_amount(self.amount, self.currency)


_CURRENCY_WORDS = {
    "inr": "INR",
    "rs": "INR",
    "rupee": "INR",
    "rupees": "INR",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
}
_MULTIPLIERS = {
    "k": Decimal(1_000),
    "thousand": Decimal(1_000),
    "l": Decimal(100_000),
    "lac": Decimal(100_000),
    "lakh": Decimal(100_000),
    "lakhs": Decimal(100_000),
    "cr": Decimal(10_000_000),
    "crore": Decimal(10_000_000),
    "crores": Decimal(10_000_000),
    "m": Decimal(1_000_000),
    "million": Decimal(1_000_000),
}


def normalize_amount(value: Any, currency: str | None = None) -> NormalizedAmount | None:
    if isinstance(value, bool) or value is None:
        return None
    detected_currency = currency.upper() if currency else None
    multiplier = Decimal(1)
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
    else:
        text = str(value).strip().casefold()
        if detected_currency is None:
            if "₹" in text:
                detected_currency = "INR"
            elif "$" in text:
                detected_currency = "USD"
        text = text.replace("₹", " ").replace("$", " ")
        for marker, marker_currency in _CURRENCY_WORDS.items():
            pattern = rf"(?<![a-z]){re.escape(marker)}(?![a-z])"
            if re.search(pattern, text):
                detected_currency = detected_currency or marker_currency
                text = re.sub(pattern, " ", text)
        numeric = re.search(r"[-+]?\d+(?:[.,]\d+)*", text)
        if numeric is None:
            return None
        suffix = text[numeric.end() :].strip()
        unit_match = re.match(
            r"(thousand|lakhs|lakh|lac|crores|crore|million|cr|k|l|m)(?![a-z])",
            suffix,
        )
        if unit_match:
            multiplier = _MULTIPLIERS[unit_match.group(1)]
        compact = numeric.group(0).replace(",", "")
        try:
            number = Decimal(compact)
        except InvalidOperation:
            return None
    amount = int((number * multiplier).to_integral_value())
    if amount < 0:
        return None
    return NormalizedAmount(amount=amount, currency=detected_currency or "INR")


def format_amount(amount: int, currency: str) -> str:
    normalized_currency = currency.upper()
    if normalized_currency == "INR":
        if amount >= 10_000_000 and amount % 100_000 == 0:
            return f"₹{_plain_decimal(Decimal(amount) / Decimal(10_000_000))} crore"
        if amount >= 100_000 and amount % 1_000 == 0:
            return f"₹{_plain_decimal(Decimal(amount) / Decimal(100_000))} lakh"
        return f"₹{amount:,}"
    if normalized_currency == "USD":
        return f"${amount:,}"
    return f"{currency.upper()} {amount:,}"


def _plain_decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")
