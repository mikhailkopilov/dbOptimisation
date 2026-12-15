"""CSV/XLSX import with immutable raw-row retention and explicit validation."""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from accounting_db.models import (
    Account,
    AccountingRecord,
    ImportBatch,
    ImportRow,
    Product,
    TaxCode,
    ValidationIssue,
)
from accounting_db.normalization import (
    amount_to_cents,
    canonical_json_hash,
    normalize_text,
    search_key,
)

SUPPORTED_SOURCE_TYPES = {
    "sales",
    "expenses",
    "payroll",
    "vat",
    "products",
    "accounts",
    "inventory",
    "refunds",
}
REQUIRED_COLUMNS = {"external_id", "date", "description", "amount", "account_code"}
ACCOUNT_REQUIRED_COLUMNS = {"account_code", "account_name", "account_type"}
PRODUCT_REQUIRED_COLUMNS = {"external_id", "sku", "product_name"}
ACCOUNT_TYPES = {"asset", "liability", "equity", "revenue", "expense"}


@dataclass(frozen=True)
class ImportResult:
    batch_id: int
    rows_read: int
    records_created: int
    errors: int
    warnings: int


def _serialise_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value)


def _normalise_headers(headers: Iterable[Any]) -> list[str]:
    return [normalize_text(_serialise_cell(header)).casefold() if header else "" for header in headers]


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _read_xlsx(path: Path) -> list[dict[str, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    worksheet = workbook.active
    rows = worksheet.iter_rows(values_only=True)
    try:
        headers = _normalise_headers(next(rows))
    except StopIteration:
        return []
    result: list[dict[str, str]] = []
    for values in rows:
        payload = {
            header: _serialise_cell(value)
            for header, value in zip(headers, values)
            if header
        }
        if any(value.strip() for value in payload.values()):
            result.append(payload)
    return result


def read_spreadsheet(path: Path) -> list[dict[str, str]]:
    """Read a supported input file into raw string-valued rows."""

    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return _read_csv(path)
    if suffix == ".xlsx":
        return _read_xlsx(path)
    raise ValueError("Only .csv and .xlsx files are supported in the MVP.")


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%d.%m.%Y").date()
        except ValueError as exc:
            raise ValueError("Date must use YYYY-MM-DD or DD.MM.YYYY.") from exc


def _semantic_hash(source_type: str, values: dict[str, Any]) -> str:
    return canonical_json_hash(
        {
            "record_type": source_type,
            "date": values["occurred_on"].isoformat(),
            "description": search_key(values["description"]),
            "counterparty": search_key(values.get("counterparty")),
            "amount_cents": values["amount_cents"],
            "reference": values.get("reference") or "",
        }
    )


def _validate_row(
    source_type: str,
    raw: dict[str, str],
    valid_accounts: set[str],
    valid_tax_codes: set[str],
) -> tuple[dict[str, Any] | None, list[tuple[str, str, str | None]]]:
    issues: list[tuple[str, str, str | None]] = []
    data = {str(key).strip().casefold(): value for key, value in raw.items()}
    missing = [column for column in REQUIRED_COLUMNS if not normalize_text(data.get(column))]
    for column in sorted(missing):
        issues.append(("missing_required_field", f"Missing required field: {column}.", column))
    if missing:
        return None, issues

    try:
        occurred_on = _parse_date(str(data["date"]).strip())
    except ValueError as exc:
        issues.append(("invalid_date", str(exc), "date"))
        occurred_on = None
    try:
        amount_cents = amount_to_cents(data["amount"])
    except ValueError as exc:
        issues.append(("invalid_amount", str(exc), "amount"))
        amount_cents = None
    account_code = normalize_text(data.get("account_code"))
    if account_code and account_code not in valid_accounts:
        issues.append(("invalid_account_code", f"Unknown account code: {account_code}.", "account_code"))
    tax_code = normalize_text(data.get("tax_code"))
    if tax_code and tax_code not in valid_tax_codes:
        issues.append(("invalid_tax_code", f"Unknown tax code: {tax_code}.", "tax_code"))
    currency = (normalize_text(data.get("currency")) or "EUR").upper()
    if currency != "EUR":
        issues.append(("unsupported_currency", "The MVP supports EUR records only.", "currency"))

    if issues or occurred_on is None or amount_cents is None:
        return None, issues
    return (
        {
            "external_id": normalize_text(data["external_id"]),
            "occurred_on": occurred_on,
            "description": normalize_text(data["description"]),
            "counterparty": normalize_text(data.get("counterparty")),
            "amount_cents": amount_cents,
            "currency": currency,
            "tax_code": tax_code,
            "account_code": account_code,
            "reference": normalize_text(data.get("reference")),
        },
        issues,
    )


def _keyed_row(raw: dict[str, str]) -> dict[str, str]:
    return {str(key).strip().casefold(): value for key, value in raw.items()}


def _parse_active(value: str | None) -> bool:
    text = (normalize_text(value) or "true").casefold()
    if text in {"true", "yes", "1", "active"}:
        return True
    if text in {"false", "no", "0", "inactive"}:
        return False
    raise ValueError("Active must be true/false, yes/no, 1/0, active, or inactive.")


def _add_issues(
    session: Session,
    import_row: ImportRow,
    issues: list[tuple[str, str, str | None]],
) -> int:
    for code, message, field_name in issues:
        session.add(
            ValidationIssue(
                import_row_id=import_row.id,
                severity="error",
                code=code,
                message=message,
                field_name=field_name,
            )
        )
    return len(issues)


def _import_reference_entities(
    session: Session,
    source_type: str,
    path: Path,
    raw_rows: list[dict[str, str]],
    file_hash: str,
) -> ImportResult:
    """Import chart-of-accounts or product reference rows without pretending they are transactions."""

    batch = ImportBatch(source_type=source_type, source_name=path.name, file_hash=file_hash)
    session.add(batch)
    session.flush()
    required = ACCOUNT_REQUIRED_COLUMNS if source_type == "accounts" else PRODUCT_REQUIRED_COLUMNS
    created = errors = 0

    for row_number, raw in enumerate(raw_rows, start=2):
        raw_payload = {str(key): _serialise_cell(value) for key, value in raw.items()}
        data = _keyed_row(raw_payload)
        external_id_key = "account_code" if source_type == "accounts" else "external_id"
        import_row = ImportRow(
            batch_id=batch.id,
            row_number=row_number,
            entity_type=source_type,
            external_id=normalize_text(data.get(external_id_key)),
            raw_payload=raw_payload,
            row_hash=canonical_json_hash(raw_payload),
        )
        session.add(import_row)
        session.flush()
        issues: list[tuple[str, str, str | None]] = []
        missing = [column for column in required if not normalize_text(data.get(column))]
        for column in sorted(missing):
            issues.append(("missing_required_field", f"Missing required field: {column}.", column))

        active = True
        try:
            active = _parse_active(data.get("active"))
        except ValueError as exc:
            issues.append(("invalid_active_value", str(exc), "active"))

        if source_type == "accounts":
            account_code = normalize_text(data.get("account_code"))
            account_type = (normalize_text(data.get("account_type")) or "").casefold()
            if account_type and account_type not in ACCOUNT_TYPES:
                issues.append(
                    (
                        "invalid_account_type",
                        "Account type must be asset, liability, equity, revenue, or expense.",
                        "account_type",
                    )
                )
            if account_code and session.scalar(select(Account).where(Account.code == account_code)):
                issues.append(
                    (
                        "duplicate_account_code",
                        "An account already uses this account code.",
                        "account_code",
                    )
                )
        else:
            sku = normalize_text(data.get("sku"))
            if sku and session.scalar(select(Product).where(Product.sku == sku)):
                issues.append(("duplicate_sku", "A product already uses this SKU.", "sku"))

        if issues:
            errors += _add_issues(session, import_row, issues)
            import_row.validation_status = "invalid"
            continue

        if source_type == "accounts":
            entity = Account(
                code=normalize_text(data.get("account_code")) or "",
                name=normalize_text(data.get("account_name")) or "",
                account_type=(normalize_text(data.get("account_type")) or "").casefold(),
                active=active,
            )
            normalized = {
                "account_code": entity.code,
                "account_name": entity.name,
                "account_type": entity.account_type,
                "active": entity.active,
            }
        else:
            name = normalize_text(data.get("product_name")) or ""
            entity = Product(
                sku=normalize_text(data.get("sku")) or "",
                raw_name=name,
                canonical_name=name,
                normalized_name=search_key(name) or "",
                active=active,
            )
            normalized = {
                "external_id": normalize_text(data.get("external_id")),
                "sku": entity.sku,
                "product_name": name,
                "active": entity.active,
            }
        session.add(entity)
        import_row.normalized_payload = normalized
        import_row.validation_status = "valid"
        created += 1

    batch.status = "completed_with_issues" if errors else "completed"
    return ImportResult(
        batch_id=batch.id,
        rows_read=len(raw_rows),
        records_created=created,
        errors=errors,
        warnings=0,
    )


def import_spreadsheet(session: Session, source_type: str, path: Path) -> ImportResult:
    """Import spreadsheet rows while keeping source values and errors recoverable."""

    source_type = source_type.casefold()
    if source_type not in SUPPORTED_SOURCE_TYPES:
        choices = ", ".join(sorted(SUPPORTED_SOURCE_TYPES))
        raise ValueError(f"Unsupported import type {source_type!r}. Choose one of: {choices}.")
    if not path.is_file():
        raise ValueError(f"File does not exist: {path}.")

    raw_rows = read_spreadsheet(path)
    file_hash = sha256(path.read_bytes()).hexdigest()
    if source_type in {"accounts", "products"}:
        return _import_reference_entities(session, source_type, path, raw_rows, file_hash)
    batch = ImportBatch(source_type=source_type, source_name=path.name, file_hash=file_hash)
    session.add(batch)
    session.flush()
    valid_accounts = set(session.scalars(select(Account.code)).all())
    valid_tax_codes = set(session.scalars(select(TaxCode.code)).all())
    records_created = errors = warnings = 0

    for row_number, raw in enumerate(raw_rows, start=2):
        raw_payload = {str(key): _serialise_cell(value) for key, value in raw.items()}
        import_row = ImportRow(
            batch_id=batch.id,
            row_number=row_number,
            entity_type=source_type,
            external_id=normalize_text(raw_payload.get("external_id")),
            raw_payload=raw_payload,
            row_hash=canonical_json_hash(raw_payload),
        )
        session.add(import_row)
        session.flush()
        parsed, issues = _validate_row(source_type, raw_payload, valid_accounts, valid_tax_codes)
        if parsed is not None:
            existing = session.scalar(
                select(AccountingRecord).where(
                    AccountingRecord.record_type == source_type,
                    AccountingRecord.external_id == parsed["external_id"],
                )
            )
            if existing is not None:
                issues.append(
                    (
                        "duplicate_external_id",
                        "An active record already uses this external ID for this record type.",
                        "external_id",
                    )
                )

        errors += _add_issues(session, import_row, issues)
        if issues or parsed is None:
            import_row.validation_status = "invalid"
            continue

        import_row.normalized_payload = {
            key: value.isoformat() if isinstance(value, date) else value for key, value in parsed.items()
        }
        import_row.validation_status = "valid"
        record = AccountingRecord(
            import_row_id=import_row.id,
            record_type=source_type,
            external_id=parsed["external_id"],
            occurred_on=parsed["occurred_on"],
            description_raw=parsed["description"],
            counterparty_raw=parsed["counterparty"],
            amount_cents=parsed["amount_cents"],
            currency=parsed["currency"],
            tax_code=parsed["tax_code"],
            account_code=parsed["account_code"],
            reference=parsed["reference"],
            source_hash=_semantic_hash(source_type, parsed),
        )
        session.add(record)
        records_created += 1

    batch.status = "completed_with_issues" if errors else "completed"
    return ImportResult(
        batch_id=batch.id,
        rows_read=len(raw_rows),
        records_created=records_created,
        errors=errors,
        warnings=warnings,
    )
