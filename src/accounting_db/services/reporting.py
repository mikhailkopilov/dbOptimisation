"""Search and reporting queries for the terminal interface."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from accounting_db.models import AccountingRecord, AuditEvent, CleanupProposal, ValidationIssue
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


def search_records(
    session: Session, query: str, entity_type: str | None = None, limit: int = 20
) -> list[SearchResult]:
    terms = [term for term in query.strip().split() if term]
    if not terms:
        return []
    # Each word must match one searchable field. This keeps natural terminal searches
    # useful when descriptions include extra words, e.g. "marketplace service fee".
    statement = select(AccountingRecord).where(
        and_(
            *[
                or_(
                    AccountingRecord.description_raw.ilike(f"%{term}%"),
                    AccountingRecord.description_normalized.ilike(f"%{term}%"),
                    AccountingRecord.counterparty_raw.ilike(f"%{term}%"),
                    AccountingRecord.counterparty_normalized.ilike(f"%{term}%"),
                    AccountingRecord.external_id.ilike(f"%{term}%"),
                    AccountingRecord.reference.ilike(f"%{term}%"),
                )
                for term in terms
            ]
        )
    )
    if entity_type:
        statement = statement.where(AccountingRecord.record_type == entity_type)
    records = session.scalars(statement.order_by(AccountingRecord.occurred_on.desc()).limit(limit)).all()
    return [
        SearchResult(
            id=record.id,
            record_type=record.record_type,
            occurred_on=record.occurred_on.isoformat(),
            description=record.description_raw or "",
            counterparty=record.counterparty_raw or "",
            amount=str(cents_to_decimal(record.amount_cents)),
            external_id=record.external_id or "",
            status=record.status,
        )
        for record in records
    ]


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
