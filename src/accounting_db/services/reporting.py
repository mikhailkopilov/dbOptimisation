"""Search, detail views, and reporting queries for the terminal interface."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from accounting_db.models import (
    AccountingRecord,
    AuditEvent,
    CleanupProposal,
    ImportRow,
    JournalEntry,
    JournalLine,
    PayRun,
    ProposalRecord,
    ValidationIssue,
    VatRecord,
)
from accounting_db.normalization import cents_to_decimal


@dataclass(frozen=True)
class SearchResult:
    id: int
    record_type: str
    occurred_on: str
    description: str
    counterparty: str
    amount: str
    external_id: str
    status: str
    account_code: str = ""
    tax_code: str = ""
    reference: str = ""


@dataclass(frozen=True)
class RecordDetail:
    id: int
    record_type: str
    external_id: str | None
    occurred_on: str
    description_raw: str | None
    description_normalized: str | None
    counterparty_raw: str | None
    counterparty_normalized: str | None
    amount: str
    currency: str
    account_code: str | None
    tax_code: str | None
    reference: str | None
    status: str
    duplicate_of_id: int | None
    related_group_key: str | None = None
    import_source: dict[str, Any] | None = None
    journal_lines: list[dict[str, Any]] = field(default_factory=list)
    validation_issues: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    vat_records: list[dict[str, Any]] = field(default_factory=list)
    pay_runs: list[dict[str, Any]] = field(default_factory=list)


def search_records(
    session: Session,
    query: str = "",
    *,
    entity_type: str | None = None,
    status: str | None = None,
    account_code: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 20,
) -> list[SearchResult]:
    terms = [term for term in query.strip().split() if term]
    if not terms and not any((entity_type, status, account_code, date_from, date_to)):
        return []

    statement = select(AccountingRecord)
    if terms:
        # Each word must match one searchable field so natural terminal searches
        # match both original and normalized values, IDs, and related fields.
        statement = statement.where(
            and_(
                *[
                    or_(
                        AccountingRecord.description_raw.ilike(f"%{term}%"),
                        AccountingRecord.description_normalized.ilike(f"%{term}%"),
                        AccountingRecord.counterparty_raw.ilike(f"%{term}%"),
                        AccountingRecord.counterparty_normalized.ilike(f"%{term}%"),
                        AccountingRecord.external_id.ilike(f"%{term}%"),
                        AccountingRecord.reference.ilike(f"%{term}%"),
                        AccountingRecord.account_code.ilike(f"%{term}%"),
                        AccountingRecord.tax_code.ilike(f"%{term}%"),
                    )
                    for term in terms
                ]
            )
        )
    if entity_type:
        statement = statement.where(AccountingRecord.record_type == entity_type.casefold())
    if status:
        statement = statement.where(AccountingRecord.status == status.casefold())
    if account_code:
        statement = statement.where(AccountingRecord.account_code == account_code)
    if date_from:
        statement = statement.where(AccountingRecord.occurred_on >= date_from)
    if date_to:
        statement = statement.where(AccountingRecord.occurred_on <= date_to)

    records = session.scalars(
        statement.order_by(AccountingRecord.occurred_on.desc(), AccountingRecord.id.desc()).limit(limit)
    ).all()
    return [
        SearchResult(
            id=record.id,
            record_type=record.record_type,
            occurred_on=record.occurred_on.isoformat(),
            description=record.description_normalized or record.description_raw or "",
            counterparty=record.counterparty_normalized or record.counterparty_raw or "",
            amount=str(cents_to_decimal(record.amount_cents)),
            external_id=record.external_id or "",
            status=record.status,
            account_code=record.account_code or "",
            tax_code=record.tax_code or "",
            reference=record.reference or "",
        )
        for record in records
    ]


def get_record_detail(session: Session, record_id: int) -> RecordDetail | None:
    """Return full provenance, raw/normalized fields, journal lines, issues, and proposals."""

    record = session.scalar(
        select(AccountingRecord)
        .options(
            selectinload(AccountingRecord.import_row).selectinload(ImportRow.batch),
            selectinload(AccountingRecord.journal_entries)
            .selectinload(JournalEntry.lines)
            .selectinload(JournalLine.account),
        )
        .where(AccountingRecord.id == record_id)
    )
    if record is None:
        return None

    import_source: dict[str, Any] | None = None
    if record.import_row is not None:
        import_source = {
            "batch_id": record.import_row.batch_id,
            "source_name": record.import_row.batch.source_name if record.import_row.batch else "",
            "row_number": record.import_row.row_number,
            "validation_status": record.import_row.validation_status,
            "raw_payload": record.import_row.raw_payload,
        }

    journal_lines: list[dict[str, Any]] = []
    for entry in record.journal_entries:
        for line in entry.lines:
            journal_lines.append(
                {
                    "entry_id": entry.id,
                    "status": entry.status,
                    "account_code": line.account.code if line.account else "",
                    "debit": str(cents_to_decimal(line.debit_cents)),
                    "credit": str(cents_to_decimal(line.credit_cents)),
                }
            )

    issue_filters = [ValidationIssue.record_id == record.id]
    if record.import_row_id is not None:
        issue_filters.append(ValidationIssue.import_row_id == record.import_row_id)
    issues = session.scalars(select(ValidationIssue).where(or_(*issue_filters)).order_by(ValidationIssue.id)).all()
    issue_dicts = [
        {
            "id": issue.id,
            "severity": issue.severity,
            "code": issue.code,
            "field": issue.field_name or "",
            "message": issue.message,
            "resolved": issue.resolved,
        }
        for issue in issues
    ]

    proposal_links = session.scalars(
        select(ProposalRecord)
        .options(selectinload(ProposalRecord.proposal))
        .where(ProposalRecord.record_id == record.id)
        .order_by(ProposalRecord.proposal_id)
    ).all()
    proposal_dicts = [
        {
            "proposal_id": link.proposal_id,
            "role": link.role,
            "proposal_type": link.proposal.proposal_type,
            "status": link.proposal.status,
            "confidence": link.proposal.confidence,
        }
        for link in proposal_links
    ]

    vat_rows = session.scalars(select(VatRecord).where(VatRecord.source_record_id == record.id)).all()
    vat_dicts = [
        {
            "id": row.id,
            "record_kind": row.record_kind,
            "taxable_amount": str(cents_to_decimal(row.taxable_amount_cents)),
            "tax_amount": str(cents_to_decimal(row.tax_amount_cents)),
        }
        for row in vat_rows
    ]

    pay_rows = session.scalars(select(PayRun).where(PayRun.source_record_id == record.id)).all()
    pay_dicts = [
        {
            "id": row.id,
            "gross_pay": str(cents_to_decimal(row.gross_pay_cents)),
            "deductions": str(cents_to_decimal(row.deductions_cents)),
            "employer_contributions": str(cents_to_decimal(row.employer_contributions_cents)),
            "net_pay": str(cents_to_decimal(row.net_pay_cents)),
            "status": row.status,
        }
        for row in pay_rows
    ]

    return RecordDetail(
        id=record.id,
        record_type=record.record_type,
        external_id=record.external_id,
        occurred_on=record.occurred_on.isoformat(),
        description_raw=record.description_raw,
        description_normalized=record.description_normalized,
        counterparty_raw=record.counterparty_raw,
        counterparty_normalized=record.counterparty_normalized,
        amount=str(cents_to_decimal(record.amount_cents)),
        currency=record.currency,
        account_code=record.account_code,
        tax_code=record.tax_code,
        reference=record.reference,
        status=record.status,
        duplicate_of_id=record.duplicate_of_id,
        related_group_key=record.related_group_key,
        import_source=import_source,
        journal_lines=journal_lines,
        validation_issues=issue_dicts,
        proposals=proposal_dicts,
        vat_records=vat_dicts,
        pay_runs=pay_dicts,
    )


def data_quality_summary(session: Session) -> dict[str, object]:
    issues = session.scalars(select(ValidationIssue).where(ValidationIssue.resolved.is_(False))).all()
    proposals = session.scalars(select(CleanupProposal)).all()
    records = session.scalars(select(AccountingRecord)).all()
    unresolved_by_code = Counter(issue.code for issue in issues)
    pending = sum(proposal.status == "pending" for proposal in proposals)
    return {
        "records": len(records),
        "active_records": sum(record.duplicate_of_id is None for record in records),
        "unresolved_errors": sum(issue.severity == "error" for issue in issues),
        "unresolved_warnings": sum(issue.severity == "warning" for issue in issues),
        "pending_proposals": pending,
        "issues_by_code": dict(sorted(unresolved_by_code.items())),
    }


def audit_events(session: Session, proposal_id: int | None = None) -> list[AuditEvent]:
    statement = select(AuditEvent).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
    if proposal_id is not None:
        statement = statement.where(AuditEvent.proposal_id == proposal_id)
    return list(session.scalars(statement).all())
