"""Safe, explicit normalization helpers used by import and optimization flows."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from typing import Any

EMPTY_MARKERS = {"", "-", "n/a", "na", "none", "null"}


def normalize_text(value: str | None) -> str | None:
    """Normalize unambiguous display formatting without changing the source value."""

    if value is None:
        return None
    normalized = re.sub(r"\s+", " ", str(value).strip())
    if normalized.casefold() in EMPTY_MARKERS:
        return None
    return normalized


def search_key(value: str | None) -> str | None:
    """Create a case-insensitive key suitable for lookup and similarity checks."""

    normalized = normalize_text(value)
    return normalized.casefold() if normalized else None


def amount_to_cents(value: Any) -> int:
    """Parse an EUR amount into integer cents without using binary floats."""

    if value is None or str(value).strip() == "":
        raise ValueError("Amount is required.")
    text = str(value).strip().replace("€", "").replace(" ", "")
    if text.count(",") == 1 and text.count(".") >= 1:
        text = text.replace(".", "").replace(",", ".")
    elif text.count(",") == 1:
        text = text.replace(",", ".")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid amount: {value!r}.") from exc
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def cents_to_decimal(cents: int) -> Decimal:
    """Convert stored cents to a display-ready decimal value."""

    return (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"))


def canonical_json_hash(payload: dict[str, Any]) -> str:
    """Return a stable hash for duplicate detection while retaining source data."""

    items = "|".join(f"{key}={payload.get(key)!r}" for key in sorted(payload))
    return sha256(items.encode("utf-8")).hexdigest()
