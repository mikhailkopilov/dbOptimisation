"""CSV/XLSX import with immutable raw-row retention and explicit validation."""

from __future__ import annotations

import calendar
import csv
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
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
    Employee,
    ImportBatch,
    ImportRow,
    PayrollPeriod,
    PayRun,
    Product,
    TaxCode,
    ValidationIssue,
    VatPeriod,
    VatRecord,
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
ALLOWABLE_RECORD_STATUSES = {"active", "draft", "posted", "pending", "cancelled"}

DEFAULT_SHEET_NAMES: dict[str, tuple[str, ...]] = {
    "accounts": ("Chart of accounts", "Accounts"),
    "products": ("Products",),
    "sales": ("Sales and refunds", "Sales"),
    "refunds": ("Sales and refunds", "Refunds"),
    "expenses": ("Expenses",),
    "inventory": ("Inventory",),
    "payroll": ("Payroll",),
    "vat": ("VAT",),
}

VAT_PERIOD_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
VAT_PERIOD_QUARTER_RE = re.compile(r"^(\d{4})-Q([1-4])$", re.IGNORECASE)


@dataclass(frozen=True)
class RowIssue:
    row_number: int
    severity: str
    code: str
    message: str
    field_name: str | None = None


@dataclass(frozen=True)
class ImportResult:
    batch_id: int
    rows_read: int
    records_created: int
    errors: int
    warnings: int
    issues: list[RowIssue] = field(default_factory=list)


def _serialise_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value)


def _normalise_headers(headers: Iterable[Any]) -> list[str]:
    result: list[str] = []
    for header in headers:
        text = normalize_text(_serialise_cell(header)) if header else None
        result.append(text.casefold() if text else "")
    return result


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _select_worksheet(workbook: Any, source_type: str | None, sheet_name: str | None) -> Any:
    sheet_names: list[str] = list(workbook.sheetnames)
    by_lower = {name.casefold(): name for name in sheet_names}

    if sheet_name:
        matched = by_lower.get(sheet_name.strip().casefold())
        if matched is None:
            available = ", ".join(sheet_names)
            raise ValueError(f"Worksheet {sheet_name!r} not found. Available sheets: {available}.")
        return workbook[matched]

    if len(sheet_names) == 1:
        return workbook[sheet_names[0]]

    if source_type:
        for candidate in DEFAULT_SHEET_NAMES.get(source_type.casefold(), ()):
            matched = by_lower.get(candidate.casefold())
            if matched is not None:
                return workbook[matched]

    active = workbook.active
    if active.title.casefold() in {"read me", "readme", "instructions"}:
        available = ", ".join(sheet_names)
        raise ValueError(
            f"Could not determine a data worksheet for {source_type!r}. "
            f"Pass --sheet with one of: {available}."
        )
    return active


def _read_xlsx(
    path: Path, source_type: str | None = None, sheet_name: str | None = None
) -> list[dict[str, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        worksheet = _select_worksheet(workbook, source_type=source_type, sheet_name=sheet_name)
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
    finally:
        workbook.close()


def read_spreadsheet(
    path: Path, source_type: str | None = None, sheet_name: str | None = None
) -> list[dict[str, str]]:
    """Read a supported input file into raw string-valued rows."""

    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return _read_csv(path)
    if suffix == ".xlsx":
        return _read_xlsx(path, source_type=source_type, sheet_name=sheet_name)
    raise ValueError("Only .csv and .xlsx files are supported in the MVP.")


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%d.%m.%Y").date()
        except ValueError as exc:
            raise ValueError("Date must use YYYY-MM-DD or DD.MM.YYYY.") from exc


def _parse_vat_period(value: str) -> tuple[date, date]:
    month_match = VAT_PERIOD_MONTH_RE.match(value)
    if month_match:
        year = int(month_match.group(1))
        month = int(month_match.group(2))
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, 1), date(year, month, last_day)
    quarter_match = VAT_PERIOD_QUARTER_RE.match(value)
    if quarter_match:
        year = int(quarter_match.group(1))
        quarter = int(quarter_match.group(2))
        start_month = (quarter - 1) * 3 + 1
        end_month = start_month + 2
        last_day = calendar.monthrange(year, end_month)[1]
        return date(year, start_month, 1), date(year, end_month, last_day)
    raise ValueError("VAT period must use YYYY-MM or YYYY-Q[1-4].")


def _month_bounds(occurred_on: date) -> tuple[date, date]:
    last_day = calendar.monthrange(occurred_on.year, occurred_on.month)[1]
    return date(occurred_on.year, occurred_on.month, 1), date(occurred_on.year, occurred_on.month, last_day)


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


def _validate_payroll_fields(
    data: dict[str, str], amount_cents: int | None
) -> tuple[dict[str, Any], list[tuple[str, str, str, str | None]]]:
    issues: list[tuple[str, str, str, str | None]] = []
    parsed_payroll: dict[str, Any] = {}
    employee_external_id = normalize_text(data.get("employee_external_id"))
    if employee_external_id:
        parsed_payroll["employee_external_id"] = employee_external_id

    numeric_fields = ("gross_pay", "deductions", "employer_contributions", "net_pay")
    for field_name in numeric_fields:
        raw_val = normalize_text(data.get(field_name))
        if raw_val is None:
            continue
        try:
            cents = amount_to_cents(raw_val)
        except ValueError as exc:
            issues.append(("error", "invalid_payroll_amount", str(exc), field_name))
            continue
        if cents < 0:
            issues.append(
                ("error", "invalid_payroll_amount", f"{field_name} cannot be negative.", field_name)
            )
            continue
        parsed_payroll[f"{field_name}_cents"] = cents

    gross = parsed_payroll.get("gross_pay_cents")
    deductions = parsed_payroll.get("deductions_cents")
    net = parsed_payroll.get("net_pay_cents")
    if gross is not None and deductions is not None and net is not None:
        if gross - deductions != net:
            issues.append(
                (
                    "error",
                    "payroll_net_mismatch",
                    "gross_pay minus deductions must equal net_pay.",
                    "net_pay",
                )
            )
    if net is not None and amount_cents is not None and abs(amount_cents) != net:
        issues.append(
            (
                "warning",
                "payroll_amount_net_mismatch",
                "Transaction amount magnitude does not match payroll net_pay.",
                "net_pay",
            )
        )
    return parsed_payroll, issues


def _validate_vat_fields(
    data: dict[str, str], tax_code_obj: TaxCode | None
) -> tuple[dict[str, Any], list[tuple[str, str, str, str | None]]]:
    issues: list[tuple[str, str, str, str | None]] = []
    parsed_vat: dict[str, Any] = {}

    for field_name in ("taxable_amount", "tax_amount"):
        raw_val = normalize_text(data.get(field_name))
        if raw_val is None:
            continue
        try:
            parsed_vat[f"{field_name}_cents"] = amount_to_cents(raw_val)
        except ValueError as exc:
            issues.append(("error", "invalid_vat_amount", str(exc), field_name))

    vat_period_raw = normalize_text(data.get("vat_period"))
    if vat_period_raw is not None:
        try:
            period_start, period_end = _parse_vat_period(vat_period_raw)
            parsed_vat["vat_period"] = vat_period_raw
            parsed_vat["vat_period_start"] = period_start
            parsed_vat["vat_period_end"] = period_end
        except ValueError as exc:
            issues.append(("error", "invalid_vat_period", str(exc), "vat_period"))

    taxable = parsed_vat.get("taxable_amount_cents")
    tax_amt = parsed_vat.get("tax_amount_cents")
    if taxable is not None and tax_amt is not None and tax_code_obj is not None:
        expected = round(abs(taxable) * float(tax_code_obj.rate))
        if abs(abs(tax_amt) - expected) > 2:
            issues.append(
                (
                    "warning",
                    "vat_tax_amount_mismatch",
                    f"tax_amount ({tax_amt} cents) differs from expected {expected} cents for {tax_code_obj.code}.",
                    "tax_amount",
                )
            )
    return parsed_vat, issues


def _validate_row(
    source_type: str,
    raw: dict[str, str],
    valid_accounts: set[str],
    valid_tax_codes: dict[str, TaxCode],
) -> tuple[dict[str, Any] | None, list[tuple[str, str, str, str | None]]]:
    issues: list[tuple[str, str, str, str | None]] = []
    data = {str(key).strip().casefold(): value for key, value in raw.items()}
    missing = [column for column in REQUIRED_COLUMNS if not normalize_text(data.get(column))]
    for column in sorted(missing):
        issues.append(("error", "missing_required_field", f"Missing required field: {column}.", column))
    if missing:
        return None, issues

    try:
        occurred_on = _parse_date(str(data["date"]).strip())
    except ValueError as exc:
        issues.append(("error", "invalid_date", str(exc), "date"))
        occurred_on = None
    try:
        amount_cents = amount_to_cents(data["amount"])
    except ValueError as exc:
        issues.append(("error", "invalid_amount", str(exc), "amount"))
        amount_cents = None
    account_code = normalize_text(data.get("account_code"))
    if account_code and account_code not in valid_accounts:
        issues.append(("error", "invalid_account_code", f"Unknown account code: {account_code}.", "account_code"))
    tax_code = normalize_text(data.get("tax_code"))
    tax_code_obj = valid_tax_codes.get(tax_code) if tax_code else None
    if tax_code and tax_code_obj is None:
        issues.append(("error", "invalid_tax_code", f"Unknown tax code: {tax_code}.", "tax_code"))
    currency = (normalize_text(data.get("currency")) or "EUR").upper()
    if currency != "EUR":
        issues.append(("error", "unsupported_currency", "The MVP supports EUR records only.", "currency"))

    status_raw = normalize_text(data.get("status"))
    status = status_raw.casefold() if status_raw else "active"
    if status not in ALLOWABLE_RECORD_STATUSES:
        allowed = ", ".join(sorted(ALLOWABLE_RECORD_STATUSES))
        issues.append(("error", "invalid_status", f"Status must be one of: {allowed}.", "status"))

    payroll_extra: dict[str, Any] = {}
    vat_extra: dict[str, Any] = {}
    if source_type == "payroll":
        payroll_extra, payroll_issues = _validate_payroll_fields(data, amount_cents)
        issues.extend(payroll_issues)
    elif source_type == "vat":
        vat_extra, vat_issues = _validate_vat_fields(data, tax_code_obj)
        issues.extend(vat_issues)

    has_errors = any(severity == "error" for severity, _, _, _ in issues)
    if has_errors or occurred_on is None or amount_cents is None:
        return None, issues

    description_raw = data.get("description")
    counterparty_raw = data.get("counterparty")
    reference_raw = data.get("reference")
    return (
        {
            "external_id": normalize_text(data["external_id"]),
            "occurred_on": occurred_on,
            "description": normalize_text(description_raw),
            "description_raw": description_raw if description_raw != "" else None,
            "counterparty": normalize_text(counterparty_raw),
            "counterparty_raw": counterparty_raw if counterparty_raw and counterparty_raw != "" else None,
            "amount_cents": amount_cents,
            "currency": currency,
            "tax_code": tax_code,
            "account_code": account_code,
            "reference": normalize_text(reference_raw),
            "reference_raw": reference_raw if reference_raw and reference_raw != "" else None,
            "status": status,
            "payroll": payroll_extra,
            "vat": vat_extra,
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
    issues: list[tuple[str, str, str, str | None]],
    collected: list[RowIssue],
    record_id: int | None = None,
) -> tuple[int, int]:
    error_count = warning_count = 0
    for severity, code, message, field_name in issues:
        session.add(
            ValidationIssue(
                import_row_id=import_row.id,
                record_id=record_id,
                severity=severity,
                code=code,
                message=message,
                field_name=field_name,
            )
        )
        collected.append(
            RowIssue(
                row_number=import_row.row_number,
                severity=severity,
                code=code,
                message=message,
                field_name=field_name,
            )
        )
        if severity == "error":
            error_count += 1
        else:
            warning_count += 1
    return error_count, warning_count


def _persist_payroll_details(
    session: Session, record: AccountingRecord, payroll_data: dict[str, Any]
) -> None:
    if not payroll_data:
        return
    emp_ext_id = payroll_data.get("employee_external_id")
    employee: Employee | None = None
    if emp_ext_id:
        employee = session.scalar(select(Employee).where(Employee.external_id == emp_ext_id))
    if employee is None and record.counterparty_raw:
        norm_name = search_key(record.counterparty_raw)
        if norm_name:
            employee = session.scalar(select(Employee).where(Employee.normalized_name == norm_name))
    if employee is None:
        raw_name = record.counterparty_raw or emp_ext_id or "Unknown employee"
        employee = Employee(
            external_id=emp_ext_id,
            raw_name=raw_name,
            canonical_name=normalize_text(raw_name),
            normalized_name=search_key(raw_name) or "",
        )
        session.add(employee)
        session.flush()

    period_start, period_end = _month_bounds(record.occurred_on)
    payroll_period = session.scalar(
        select(PayrollPeriod).where(
            PayrollPeriod.period_start == period_start,
            PayrollPeriod.period_end == period_end,
        )
    )
    if payroll_period is None:
        payroll_period = PayrollPeriod(period_start=period_start, period_end=period_end, status="imported")
        session.add(payroll_period)
        session.flush()

    net_cents = payroll_data.get("net_pay_cents", abs(record.amount_cents))
    gross_cents = payroll_data.get("gross_pay_cents", net_cents)
    deductions_cents = payroll_data.get("deductions_cents", max(gross_cents - net_cents, 0))
    employer_cents = payroll_data.get("employer_contributions_cents", 0)
    session.add(
        PayRun(
            payroll_period_id=payroll_period.id,
            employee_id=employee.id,
            source_record_id=record.id,
            gross_pay_cents=gross_cents,
            deductions_cents=deductions_cents,
            employer_contributions_cents=employer_cents,
            net_pay_cents=net_cents,
            status="imported",
        )
    )


def _persist_vat_details(
    session: Session,
    record: AccountingRecord,
    vat_data: dict[str, Any],
    tax_code_obj: TaxCode | None,
) -> None:
    if not vat_data:
        return
    period_start = vat_data.get("vat_period_start")
    period_end = vat_data.get("vat_period_end")
    if period_start is None or period_end is None:
        period_start, period_end = _month_bounds(record.occurred_on)

    vat_period = session.scalar(
        select(VatPeriod).where(
            VatPeriod.period_start == period_start,
            VatPeriod.period_end == period_end,
        )
    )
    if vat_period is None:
        vat_period = VatPeriod(period_start=period_start, period_end=period_end, status="imported")
        session.add(vat_period)
        session.flush()

    record_kind = tax_code_obj.tax_type if tax_code_obj is not None else "payment"
    session.add(
        VatRecord(
            source_record_id=record.id,
            vat_period_id=vat_period.id,
            tax_code_id=tax_code_obj.id if tax_code_obj else None,
            taxable_amount_cents=vat_data.get("taxable_amount_cents", 0),
            tax_amount_cents=vat_data.get("tax_amount_cents", record.amount_cents),
            record_kind=record_kind,
        )
    )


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
    created = errors = warnings = 0
    collected_issues: list[RowIssue] = []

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
        issues: list[tuple[str, str, str, str | None]] = []
        missing = [column for column in required if not normalize_text(data.get(column))]
        for column in sorted(missing):
            issues.append(("error", "missing_required_field", f"Missing required field: {column}.", column))

        active = True
        try:
            active = _parse_active(data.get("active"))
        except ValueError as exc:
            issues.append(("error", "invalid_active_value", str(exc), "active"))

        if source_type == "accounts":
            account_code = normalize_text(data.get("account_code"))
            account_type = (normalize_text(data.get("account_type")) or "").casefold()
            if account_type and account_type not in ACCOUNT_TYPES:
                issues.append(
                    (
                        "error",
                        "invalid_account_type",
                        "Account type must be asset, liability, equity, revenue, or expense.",
                        "account_type",
                    )
                )
            if account_code and session.scalar(select(Account).where(Account.code == account_code)):
                issues.append(
                    (
                        "error",
                        "duplicate_account_code",
                        "An account already uses this account code.",
                        "account_code",
                    )
                )
        else:
            sku = normalize_text(data.get("sku"))
            if sku and session.scalar(select(Product).where(Product.sku == sku)):
                issues.append(("error", "duplicate_sku", "A product already uses this SKU.", "sku"))

        if issues:
            err_delta, warn_delta = _add_issues(session, import_row, issues, collected_issues)
            errors += err_delta
            warnings += warn_delta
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
            raw_product_name = data.get("product_name") or ""
            clean_name = normalize_text(raw_product_name) or ""
            entity = Product(
                sku=normalize_text(data.get("sku")) or "",
                raw_name=raw_product_name,
                canonical_name=clean_name,
                normalized_name=search_key(raw_product_name) or "",
                active=active,
            )
            normalized = {
                "external_id": normalize_text(data.get("external_id")),
                "sku": entity.sku,
                "product_name": clean_name,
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
        warnings=warnings,
        issues=collected_issues,
    )


def import_spreadsheet(
    session: Session,
    source_type: str,
    path: Path,
    sheet_name: str | None = None,
) -> ImportResult:
    """Import spreadsheet rows while keeping source values and errors recoverable."""

    source_type = source_type.casefold()
    if source_type not in SUPPORTED_SOURCE_TYPES:
        choices = ", ".join(sorted(SUPPORTED_SOURCE_TYPES))
        raise ValueError(f"Unsupported import type {source_type!r}. Choose one of: {choices}.")
    if not path.is_file():
        raise ValueError(f"File does not exist: {path}.")

    raw_rows = read_spreadsheet(path, source_type=source_type, sheet_name=sheet_name)
    file_hash = sha256(path.read_bytes()).hexdigest()
    if source_type in {"accounts", "products"}:
        return _import_reference_entities(session, source_type, path, raw_rows, file_hash)

    batch = ImportBatch(source_type=source_type, source_name=path.name, file_hash=file_hash)
    session.add(batch)
    session.flush()
    valid_accounts = set(session.scalars(select(Account.code)).all())
    valid_tax_codes = {tc.code: tc for tc in session.scalars(select(TaxCode)).all()}
    records_created = errors = warnings = 0
    collected_issues: list[RowIssue] = []

    for row_number, raw in enumerate(raw_rows, start=2):
        raw_payload = {str(key): _serialise_cell(value) for key, value in raw.items()}
        keyed = _keyed_row(raw_payload)
        import_row = ImportRow(
            batch_id=batch.id,
            row_number=row_number,
            entity_type=source_type,
            external_id=normalize_text(keyed.get("external_id")),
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
                        "error",
                        "duplicate_external_id",
                        "An active record already uses this external ID for this record type.",
                        "external_id",
                    )
                )

        has_errors = any(severity == "error" for severity, _, _, _ in issues)
        if has_errors or parsed is None:
            err_delta, warn_delta = _add_issues(session, import_row, issues, collected_issues)
            errors += err_delta
            warnings += warn_delta
            import_row.validation_status = "invalid"
            continue

        normalized_payload: dict[str, Any] = {
            "external_id": parsed["external_id"],
            "occurred_on": parsed["occurred_on"].isoformat(),
            "description": parsed["description"],
            "counterparty": parsed["counterparty"],
            "amount_cents": parsed["amount_cents"],
            "currency": parsed["currency"],
            "tax_code": parsed["tax_code"],
            "account_code": parsed["account_code"],
            "reference": parsed["reference"],
            "status": parsed["status"],
        }
        if parsed["payroll"]:
            normalized_payload["payroll"] = parsed["payroll"]
        if parsed["vat"]:
            normalized_payload["vat"] = {
                key: value.isoformat() if isinstance(value, date) else value
                for key, value in parsed["vat"].items()
            }
        import_row.normalized_payload = normalized_payload
        import_row.validation_status = "valid"

        record = AccountingRecord(
            import_row_id=import_row.id,
            record_type=source_type,
            external_id=parsed["external_id"],
            occurred_on=parsed["occurred_on"],
            description_raw=parsed["description_raw"],
            counterparty_raw=parsed["counterparty_raw"],
            amount_cents=parsed["amount_cents"],
            currency=parsed["currency"],
            tax_code=parsed["tax_code"],
            account_code=parsed["account_code"],
            reference=parsed["reference_raw"],
            status=parsed["status"],
            source_hash=_semantic_hash(source_type, parsed),
        )
        session.add(record)
        session.flush()

        if issues:
            err_delta, warn_delta = _add_issues(
                session, import_row, issues, collected_issues, record_id=record.id
            )
            errors += err_delta
            warnings += warn_delta

        if source_type == "payroll" and parsed["payroll"]:
            _persist_payroll_details(session, record, parsed["payroll"])
        elif source_type == "vat" and parsed["vat"]:
            tax_code_obj = valid_tax_codes.get(parsed["tax_code"]) if parsed["tax_code"] else None
            _persist_vat_details(session, record, parsed["vat"], tax_code_obj)

        records_created += 1

    batch.status = "completed_with_issues" if (errors or warnings) else "completed"
    return ImportResult(
        batch_id=batch.id,
        rows_read=len(raw_rows),
        records_created=records_created,
        errors=errors,
        warnings=warnings,
        issues=collected_issues,
    )
