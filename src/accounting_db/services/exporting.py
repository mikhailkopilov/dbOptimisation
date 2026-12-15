"""Spreadsheet exports for cleaned data, unresolved issues, and audit history."""

from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from accounting_db.models import AccountingRecord, AuditEvent, ValidationIssue
from accounting_db.normalization import cents_to_decimal

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(color="FFFFFF", bold=True)


def _write_sheet(worksheet, headers: list[str], rows: list[list[object]]) -> None:  # type: ignore[no-untyped-def]
    worksheet.append(headers)
    for cell in worksheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for row in rows:
        worksheet.append(row)
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column_index, header in enumerate(headers, start=1):
        values = [str(header)] + [str(row[column_index - 1] or "") for row in rows]
        worksheet.column_dimensions[get_column_letter(column_index)].width = min(
            max(max(map(len, values)) + 2, 12), 42
        )


def export_cleaned_data(session: Session, output_path: Path, force: bool = False) -> Path:
    """Write the three MVP export views without altering source data."""

    if output_path.exists() and not force:
        raise ValueError(f"Output already exists: {output_path}. Pass --force to replace it.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    cleaned = workbook.active
    cleaned.title = "Cleaned data"
    records = session.scalars(
        select(AccountingRecord)
        .where(AccountingRecord.duplicate_of_id.is_(None))
        .order_by(AccountingRecord.occurred_on, AccountingRecord.id)
    ).all()
    _write_sheet(
        cleaned,
        [
            "Record ID",
            "Type",
            "External ID",
            "Date",
            "Description",
            "Counterparty",
            "Amount (EUR)",
            "Tax code",
            "Account code",
            "Reference",
            "Related group",
            "Original description",
            "Original counterparty",
            "Source row ID",
        ],
        [
            [
                record.id,
                record.record_type,
                record.external_id,
                record.occurred_on.isoformat(),
                record.description_normalized or record.description_raw,
                record.counterparty_normalized or record.counterparty_raw,
                float(cents_to_decimal(record.amount_cents)),
                record.tax_code,
                record.account_code,
                record.reference,
                record.related_group_key,
                record.description_raw,
                record.counterparty_raw,
                record.import_row_id,
            ]
            for record in records
        ],
    )
    for cell in cleaned["G"][1:]:
        cell.number_format = '#,##0.00 [$€-407]'

    issues_sheet = workbook.create_sheet("Unresolved issues")
    issues = session.scalars(
        select(ValidationIssue)
        .where(ValidationIssue.resolved.is_(False))
        .order_by(ValidationIssue.id)
    ).all()
    _write_sheet(
        issues_sheet,
        ["Issue ID", "Severity", "Code", "Message", "Field", "Record ID", "Import row ID"],
        [
            [
                issue.id,
                issue.severity,
                issue.code,
                issue.message,
                issue.field_name,
                issue.record_id,
                issue.import_row_id,
            ]
            for issue in issues
        ],
    )

    audit_sheet = workbook.create_sheet("Audit log")
    events = session.scalars(select(AuditEvent).order_by(AuditEvent.id)).all()
    _write_sheet(
        audit_sheet,
        ["Event ID", "Timestamp", "Event type", "Entity type", "Entity ID", "Proposal ID", "Details"],
        [
            [
                event.id,
                event.created_at.isoformat() if event.created_at else "",
                event.event_type,
                event.entity_type,
                event.entity_id,
                event.proposal_id,
                json.dumps(event.details, sort_keys=True),
            ]
            for event in events
        ],
    )
    workbook.save(output_path)
    return output_path
