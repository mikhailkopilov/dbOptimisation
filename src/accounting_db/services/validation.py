"""Non-destructive data validation."""

from __future__ import annotations

from collections import Counter

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from accounting_db.models import Account, AccountingRecord, TaxCode, ValidationIssue


def validate_records(session: Session) -> dict[str, int]:
    """Validate searchable working records without changing the source record."""

    session.execute(delete(ValidationIssue).where(ValidationIssue.record_id.is_not(None)))
    valid_accounts = set(session.scalars(select(Account.code)).all())
    valid_tax_codes = set(session.scalars(select(TaxCode.code)).all())
    records = list(session.scalars(select(AccountingRecord)).all())
    issues: list[ValidationIssue] = []

    for record in records:
        if not record.description_raw or not record.description_raw.strip():
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="missing_description",
                    message="A description is required for search and review.",
                    field_name="description",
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
        if record.tax_code and record.tax_code not in valid_tax_codes:
            issues.append(
                ValidationIssue(
                    record_id=record.id,
                    severity="error",
                    code="invalid_tax_code",
                    message=f"Unknown tax code: {record.tax_code}.",
                    field_name="tax_code",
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

    session.add_all(issues)
    return {
        "records_checked": len(records),
        "errors": sum(issue.severity == "error" for issue in issues),
        "warnings": sum(issue.severity == "warning" for issue in issues),
    }
