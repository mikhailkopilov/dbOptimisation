"""Safe, explicit normalization helpers used by import and optimization flows."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from typing import Any

EMPTY_MARKERS = {"", "-", "n/a", "na", "none", "null"}

PRESERVED_CASE_TOKENS: dict[str, str] = {
    "gmbh": "GmbH",
    "ag": "AG",
    "ug": "UG",
    "kg": "KG",
    "ohg": "OHG",
    "gbr": "GbR",
    "se": "SE",
    "e.k.": "e.K.",
    "eu": "EU",
    "vat": "VAT",
    "ust": "USt",
    "dhl": "DHL",
    "dpd": "DPD",
    "ups": "UPS",
    "sepa": "SEPA",
    "iban": "IBAN",
    "bic": "BIC",
    "eur": "EUR",
    "sku": "SKU",
    "po": "PO",
    "id": "ID",
}

LEGAL_SUFFIX_RE = re.compile(r"\b(?:gmbh|ag|ug|kg|ohg|gbr|se|mbh|ltd|inc|co)\b", re.IGNORECASE)
ORDER_GROUP_RE = re.compile(
    r"^((?:ORDER|PAYOUT)-[A-Z0-9-]+?)(?:-(?:FEE|R|REF|REFUND|SETTLEMENT|PAYOUT|TAX|SHIP))?$",
    re.IGNORECASE,
)


def normalize_text(value: str | None) -> str | None:
    """Normalize unambiguous display formatting without changing the source value."""

    if value is None:
        return None
    normalized = re.sub(r"\s+", " ", str(value).strip())
    if normalized.casefold() in EMPTY_MARKERS:
        return None
    return normalized


def normalize_display_text(value: str | None) -> str | None:
    """Apply safe whitespace, empty-marker, and ALL-CAPS casing normalization."""

    normalized = normalize_text(value)
    if normalized is None:
        return None
    letters = [ch for ch in normalized if ch.isalpha()]
    if len(letters) >= 2 and normalized == normalized.upper() and normalized != normalized.lower():
        tokens: list[str] = []
        for token in normalized.split(" "):
            preserved = PRESERVED_CASE_TOKENS.get(token.casefold())
            if preserved is not None:
                tokens.append(preserved)
            else:
                tokens.append(token.capitalize())
        return " ".join(tokens)
    return normalized


def normalize_email(value: str | None) -> str | None:
    """Normalize unambiguous email whitespace and casing."""

    normalized = normalize_text(value)
    if normalized is None:
        return None
    cleaned = normalized.replace(" ", "").casefold()
    if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
        return normalized
    return cleaned


def search_key(value: str | None) -> str | None:
    """Create a case-insensitive key suitable for lookup and similarity checks."""

    normalized = normalize_text(value)
    return normalized.casefold() if normalized else None


def core_entity_key(value: str | None) -> str:
    """Return a suffix-stripped comparison key for alias detection."""

    key = search_key(value) or ""
    stripped = LEGAL_SUFFIX_RE.sub("", key)
    return re.sub(r"[\W_]+", " ", stripped).strip()


def order_group_base(reference: str | None) -> str | None:
    """Extract a shared order or payout key from structured online-shop references."""

    normalized = normalize_text(reference)
    if not normalized:
        return None
    match = ORDER_GROUP_RE.match(normalized)
    if not match:
        return None
    return match.group(1).upper()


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
