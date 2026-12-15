"""Non-destructive data validation."""

from __future__ import annotations

from collections import Counter, defaultdict

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from accounting_db.models import (
    Account,
    AccountingRecord,
    JournalEntry,
    PayRun,
    TaxCode,
    ValidationIssue,
)
from accounting_db.normalization import normalize_text, search_key

VALID_RECORD_STATUSES = {"active", "draft", "posted", "pending", "cancelled", "merged_duplicate"}


def validate_records(session: Session) -> dict[str, int]:
    """Validate searchable working records without changing source records."""

    session.execute(
        delete(ValidationIssue).where(
            ValidationIssue.record_id.is_not(None),
            ValidationIssue.import_row_id.is_(None),
        )
    )
    valid_accounts = set(session.scalars(select(Account.code)).all())
    valid_tax_codes = {tc.code: tc for tc in session.scalars(select(TaxCode)).all()}
    records = list(session.scalars(select(AccountingRecord)).all())
    issues: list[ValidationIssue] = []

    ref_counterparties: dict[tuple[str, str], set[str]] = defaultdict(set)
    for record in records:
        ref_key = search_key(record.reference)
        party_key = search_key(record.counterparty_normalized or record.counterparty_raw)
        if ref_key and party_key:
            ref_counterparties[(record.record_type, ref_key)].add(party_key)

    for record in records:
        if not normalize_text(record.description_raw):
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="missing_description",
                    message="A description is required for search and review.",
                    field_name="description",
                )
            )
        if not normalize_text(record.counterparty_normalized or record.counterparty_raw):
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="warning",
                    code="missing_counterparty",
                    message="Counterparty is missing or uses an empty placeholder.",
                    field_name="counterparty",
                )
            )
        if record.currency != "EUR":
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="warning",
                    code="unsupported_currency",
                    message="The MVP supports EUR mock records only.",
                    field_name="currency",
                )
            )
        if record.status not in VALID_RECORD_STATUSES:
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="invalid_status",
                    message=f"Unsupported record status: {record.status}.",
                    field_name="status",
                )
            )
        if not record.account_code or record.account_code not in valid_accounts:
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="invalid_account_code",
                    message=f"Unknown account code: {record.account_code or '(missing)'}.",
                    field_name="account_code",
                )
            )
        if record.tax_code:
            tax_code_obj = valid_tax_codes.get(record.tax_code)
            if tax_code_obj is None:
                issues.append(
                    ValidationIssue(
                        record_id=record.id,
                        severity="error",
                        code="invalid_tax_code",
                        message=f"Unknown tax code: {record.tax_code}.",
                        field_name="tax_code",
                    )
                )
            elif record.record_type == "sales" and tax_code_obj.tax_type == "input":
                issues.append(
                    ValidationIssue(
                        record_id=record.id,
                        severity="warning",
                        code="tax_code_type_mismatch",
                        message=f"Input VAT code {record.tax_code} is assigned to a sales record.",
                        field_name="tax_code",
                    )
                )
            elif record.record_type in {"expenses", "inventory"} and tax_code_obj.tax_type == "output":
                issues.append(
                    ValidationIssue(
                        record_id=record.id,
                        severity="warning",
                        code="tax_code_type_mismatch",
                        message=f"Output VAT code {record.tax_code} is assigned to an {record.record_type} record.",
                        field_name="tax_code",
                    )
                )

        ref_key = search_key(record.reference)
        if ref_key and len(ref_counterparties[(record.record_type, ref_key)]) > 1:
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="warning",
                    code="conflicting_reference",
                    message=f"Reference {record.reference!r} is linked to multiple counterparties.",
                    field_name="reference",
                )
            )

    fingerprints = Counter(
        (record.record_type, record.external_id)
        for record in records
        if record.external_id is not None
    )
    for record in records:
        if record.external_id and fingerprints[(record.record_type, record.external_id)] > 1:
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="duplicate_external_id",
                    message="External ID is duplicated within this record type.",
                    field_name="external_id",
                )
            )

    entries = session.scalars(select(JournalEntry).options(selectinload(JournalEntry.lines))).all()
    for entry in entries:
        debit_total = sum(line.debit_cents for line in entry.lines)
        credit_total = sum(line.credit_cents for line in entry.lines)
        if len(entry.lines) < 2 or debit_total != credit_total:
            issues.append(
                ValidationIssue(
                    record_id=entry.source_record_id,
                    severity="error",
                    code="unbalanced_journal_entry",
                    message=(
                        f"Journal entry {entry.id} is unbalanced "
                        f"(debits={debit_total}, credits={credit_total})."
                    ),
                    field_name="journal_entry",
                )
            )

    pay_runs = session.scalars(select(PayRun)).all()
    for pay_run in pay_runs:
        if pay_run.gross_pay_cents - pay_run.deductions_cents != pay_run.net_pay_cents:
            issues.append(
                ValidationIssue(
                    record_id=pay_run.source_record_id,
                    severity="error",
                    code="payroll_net_mismatch",
                    message=(
                        f"Pay run {pay_run.id} net pay ({pay_run.net_pay_cents}) does not match "
                        f"gross ({pay_run.gross_pay_cents}) minus deductions ({pay_run.deductions_cents})."
                    ),
                    field_name="net_pay",
                )
            )

    session.add_all(issues)
    return {
        "records_checked": len(records),
        "errors": sum(issue.severity == "error" for issue in issues),
        "warnings": sum(issue.severity == "warning" for issue in issues),
    }
