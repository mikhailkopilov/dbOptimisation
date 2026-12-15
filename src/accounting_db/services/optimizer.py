"""Reviewable duplicate and normalization proposals."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from rapidfuzz.fuzz import ratio
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from accounting_db.models import AccountingRecord, AuditEvent, CleanupProposal, ProposalRecord
from accounting_db.normalization import normalize_text, search_key


def _proposal_exists(session: Session, fingerprint: str) -> bool:
    proposals = session.scalars(
        select(CleanupProposal).where(CleanupProposal.status == "pending")
    ).all()
    return any(proposal.evidence.get("fingerprint") == fingerprint for proposal in proposals)


def _create_duplicate_proposal(
    session: Session,
    keep: AccountingRecord,
    duplicate: AccountingRecord,
    *,
    proposal_type: str,
    rule_name: str,
    confidence: int,
    evidence: dict[str, object],
) -> bool:
    fingerprint = f"{proposal_type}:{min(keep.id, duplicate.id)}:{max(keep.id, duplicate.id)}"
    if _proposal_exists(session, fingerprint):
        return False
    evidence["fingerprint"] = fingerprint
    proposal = CleanupProposal(
        proposal_type=proposal_type,
        rule_name=rule_name,
        confidence=confidence,
        evidence=evidence,
        proposed_change={
            "action": "mark_duplicate",
            "keep_record_id": keep.id,
            "duplicate_record_id": duplicate.id,
            "note": "Source rows and financial amounts remain unchanged.",
        },
    )
    proposal.records = [
        ProposalRecord(record_id=keep.id, role="keep"),
        ProposalRecord(record_id=duplicate.id, role="duplicate"),
    ]
    session.add(proposal)
    return True


def scan(session: Session, entity_type: str | None = None) -> dict[str, int]:
    """Apply safe formatting normalization and create review-required proposals."""

    statement = select(AccountingRecord).where(AccountingRecord.duplicate_of_id.is_(None))
    if entity_type:
        statement = statement.where(AccountingRecord.record_type == entity_type)
    records = list(session.scalars(statement.order_by(AccountingRecord.id)).all())
    normalizations = exact_proposals = similar_proposals = 0

    for record in records:
        before = {
            "description_normalized": record.description_normalized,
            "counterparty_normalized": record.counterparty_normalized,
        }
        after = {
            "description_normalized": normalize_text(record.description_raw),
            "counterparty_normalized": normalize_text(record.counterparty_raw),
        }
        if before != after:
            record.description_normalized = after["description_normalized"]
            record.counterparty_normalized = after["counterparty_normalized"]
            raw_values = {
                "description_normalized": record.description_raw,
                "counterparty_normalized": record.counterparty_raw,
            }
            changed_fields = {
                field: {"before": before[field], "after": after[field]}
                for field in after
                if after[field] != raw_values[field]
            }
            if not changed_fields:
                continue
            session.add(
                AuditEvent(
                    event_type="automatic_normalization",
                    entity_type="accounting_record",
                    entity_id=record.id,
                    details={"changed_fields": changed_fields},
                )
            )
            normalizations += 1

    by_hash: dict[str, list[AccountingRecord]] = defaultdict(list)
    for record in records:
        by_hash[record.source_hash].append(record)
    for matching_records in by_hash.values():
        if len(matching_records) < 2:
            continue
        keep = matching_records[0]
        for duplicate in matching_records[1:]:
            created = _create_duplicate_proposal(
                session,
                keep,
                duplicate,
                proposal_type="exact_duplicate",
                rule_name="matching_semantic_fingerprint",
                confidence=100,
                evidence={
                    "matching_fields": [
                        "record_type",
                        "date",
                        "description",
                        "counterparty",
                        "amount",
                        "reference",
                    ],
                    "source_hash": keep.source_hash,
                },
            )
            exact_proposals += int(created)

    # Keep fuzzy matching conservative: same type, date and amount, but different semantic hashes.
    for index, first in enumerate(records):
        for second in records[index + 1 :]:
            if (
                first.record_type != second.record_type
                or first.occurred_on != second.occurred_on
                or first.amount_cents != second.amount_cents
                or first.source_hash == second.source_hash
            ):
                continue
            description_score = ratio(
                search_key(first.description_raw) or "", search_key(second.description_raw) or ""
            )
            counterparty_score = ratio(
                search_key(first.counterparty_raw) or "", search_key(second.counterparty_raw) or ""
            )
            confidence = round((description_score + counterparty_score) / 2)
            if confidence < 90:
                continue
            created = _create_duplicate_proposal(
                session,
                first,
                second,
                proposal_type="possible_duplicate",
                rule_name="same_date_amount_high_text_similarity",
                confidence=confidence,
                evidence={
                    "date": first.occurred_on.isoformat(),
                    "amount_cents": first.amount_cents,
                    "description_similarity": description_score,
                    "counterparty_similarity": counterparty_score,
                },
            )
            similar_proposals += int(created)

    return {
        "records_scanned": len(records),
        "automatic_normalizations": normalizations,
        "exact_duplicate_proposals": exact_proposals,
        "possible_duplicate_proposals": similar_proposals,
    }


def get_proposal(session: Session, proposal_id: int) -> CleanupProposal | None:
    return session.scalar(
        select(CleanupProposal)
        .options(selectinload(CleanupProposal.records).selectinload(ProposalRecord.record))
        .where(CleanupProposal.id == proposal_id)
    )


def list_proposals(session: Session, status: str | None = "pending") -> list[CleanupProposal]:
    statement = select(CleanupProposal).order_by(CleanupProposal.id.desc())
    if status:
        statement = statement.where(CleanupProposal.status == status)
    return list(session.scalars(statement).all())


def apply_proposal(session: Session, proposal_id: int) -> CleanupProposal:
    """Mark a proposed duplicate without deleting or altering any source data."""

    proposal = get_proposal(session, proposal_id)
    if proposal is None:
        raise ValueError(f"Proposal {proposal_id} does not exist.")
    if proposal.status != "pending":
        raise ValueError(f"Proposal {proposal_id} is already {proposal.status}.")
    if proposal.proposed_change.get("action") != "mark_duplicate":
        raise ValueError("This MVP can only apply duplicate-marking proposals.")
    keep_id = int(proposal.proposed_change["keep_record_id"])
    duplicate_id = int(proposal.proposed_change["duplicate_record_id"])
    duplicate = session.get(AccountingRecord, duplicate_id)
    if duplicate is None:
        raise ValueError("The proposed duplicate record no longer exists.")
    duplicate.duplicate_of_id = keep_id
    duplicate.status = "merged_duplicate"
    proposal.status = "applied"
    proposal.reviewed_at = datetime.now(timezone.utc)
    session.add(
        AuditEvent(
            event_type="proposal_applied",
            entity_type="cleanup_proposal",
            entity_id=proposal.id,
            proposal_id=proposal.id,
            details={
                "keep_record_id": keep_id,
                "duplicate_record_id": duplicate_id,
                "effect": "Marked as duplicate; original source and amounts retained.",
            },
        )
    )
    return proposal


def reject_proposal(session: Session, proposal_id: int, reason: str | None = None) -> CleanupProposal:
    proposal = get_proposal(session, proposal_id)
    if proposal is None:
        raise ValueError(f"Proposal {proposal_id} does not exist.")
    if proposal.status != "pending":
        raise ValueError(f"Proposal {proposal_id} is already {proposal.status}.")
    proposal.status = "rejected"
    proposal.reviewed_at = datetime.now(timezone.utc)
    proposal.review_reason = reason
    session.add(
        AuditEvent(
            event_type="proposal_rejected",
            entity_type="cleanup_proposal",
            entity_id=proposal.id,
            proposal_id=proposal.id,
            details={"reason": reason or "No reason provided."},
        )
    )
    return proposal
