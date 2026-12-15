"""Safe automatic normalization and reviewable cleanup proposals."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from rapidfuzz.fuzz import ratio, token_set_ratio, token_sort_ratio
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from accounting_db.models import (
    AccountingRecord,
    AuditEvent,
    CleanupProposal,
    Customer,
    ProposalRecord,
    Vendor,
)
from accounting_db.normalization import (
    core_entity_key,
    normalize_display_text,
    normalize_email,
    order_group_base,
    search_key,
)

DIGITS_RE = re.compile(r"\d+")
NON_WORD_RE = re.compile(r"[\W_]+")


def _existing_proposal_fingerprints(session: Session) -> set[str]:
    proposals = session.scalars(
        select(CleanupProposal).where(CleanupProposal.status.in_(["pending", "rejected", "applied"]))
    ).all()
    fingerprints: set[str] = set()
    for proposal in proposals:
        fp = proposal.evidence.get("fingerprint")
        if isinstance(fp, str):
            fingerprints.add(fp)
    return fingerprints


def _register_proposal(
    session: Session,
    seen_fingerprints: set[str],
    *,
    fingerprint: str,
    proposal_type: str,
    rule_name: str,
    confidence: int,
    evidence: dict[str, object],
    proposed_change: dict[str, object],
    record_links: list[tuple[int, str]],
) -> bool:
    if fingerprint in seen_fingerprints:
        return False
    seen_fingerprints.add(fingerprint)
    evidence_with_fp = dict(evidence)
    evidence_with_fp["fingerprint"] = fingerprint
    proposal = CleanupProposal(
        proposal_type=proposal_type,
        rule_name=rule_name,
        confidence=confidence,
        evidence=evidence_with_fp,
        proposed_change=proposed_change,
    )
    # Deduplicate by record_id while preserving order (ProposalRecord has unique(proposal_id, record_id)).
    linked: list[ProposalRecord] = []
    seen_ids: set[int] = set()
    for record_id, role in record_links:
        if record_id in seen_ids:
            continue
        seen_ids.add(record_id)
        linked.append(ProposalRecord(record_id=record_id, role=role))
    proposal.records = linked
    session.add(proposal)
    return True


def _apply_safe_normalizations(session: Session, records: list[AccountingRecord]) -> int:
    """Apply unambiguous, reversible formatting normalizations with complete audit logging."""

    logged_normalizations = {
        (ev.entity_type, ev.entity_id)
        for ev in session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "automatic_normalization")
        ).all()
    }
    count = 0

    for record in records:
        before = {
            "description_normalized": record.description_normalized,
            "counterparty_normalized": record.counterparty_normalized,
        }
        after = {
            "description_normalized": (
                record.description_normalized
                if record.description_normalized is not None
                else normalize_display_text(record.description_raw)
            ),
            "counterparty_normalized": (
                record.counterparty_normalized
                if record.counterparty_normalized is not None
                else normalize_display_text(record.counterparty_raw)
            ),
        }
        raw_values = {
            "description_normalized": record.description_raw,
            "counterparty_normalized": record.counterparty_raw,
        }

        changed_fields: dict[str, dict[str, str | None]] = {}
        for field in ("description_normalized", "counterparty_normalized"):
            raw_val = raw_values[field]
            new_val = after[field]
            prev_val = before[field]
            # Log whenever safe normalization changed a raw string (whitespace, ALL-CAPS, empty marker).
            if raw_val is not None and new_val != raw_val:
                if prev_val != new_val or ("accounting_record", record.id) not in logged_normalizations:
                    changed_fields[field] = {
                        "raw": raw_val,
                        "before": prev_val,
                        "after": new_val,
                    }

        if before != after:
            record.description_normalized = after["description_normalized"]
            record.counterparty_normalized = after["counterparty_normalized"]

        if changed_fields:
            session.add(
                AuditEvent(
                    event_type="automatic_normalization",
                    entity_type="accounting_record",
                    entity_id=record.id,
                    details={"changed_fields": changed_fields},
                )
            )
            logged_normalizations.add(("accounting_record", record.id))
            count += 1

    # Also normalize Vendor and Customer emails when unambiguous.
    for entity_type, model in (("vendor", Vendor), ("customer", Customer)):
        for entity in session.scalars(select(model)).all():
            if not entity.email:
                continue
            cleaned = normalize_email(entity.email)
            if cleaned != entity.email:
                raw_email = entity.email
                entity.email = cleaned
                session.add(
                    AuditEvent(
                        event_type="automatic_normalization",
                        entity_type=entity_type,
                        entity_id=entity.id,
                        details={"changed_fields": {"email": {"before": raw_email, "after": cleaned}}},
                    )
                )
                count += 1

    return count


def _alias_similarity(name_a: str, name_b: str) -> int | None:
    core_a = core_entity_key(name_a)
    core_b = core_entity_key(name_b)
    if len(core_a) < 4 or len(core_b) < 4:
        return None
    direct_ratio = ratio(core_a, core_b)
    sort_ratio = token_sort_ratio(core_a, core_b)
    best_direct = max(direct_ratio, sort_ratio)
    if best_direct >= 88:
        return round(best_direct)

    tokens_a = set(core_a.split())
    tokens_b = set(core_b.split())
    if tokens_a and tokens_b and (tokens_a < tokens_b or tokens_b < tokens_a):
        smaller = core_a if tokens_a < tokens_b else core_b
        if len(smaller) >= 5:
            return round(max(85.0, min(95.0, token_set_ratio(core_a, core_b) - 5.0)))
    return None


def _detect_alias_groups(
    session: Session,
    records: list[AccountingRecord],
    seen_fingerprints: set[str],
) -> int:
    by_display: dict[str, list[AccountingRecord]] = defaultdict(list)
    for record in records:
        display = record.counterparty_normalized or normalize_display_text(record.counterparty_raw)
        if display:
            by_display[display].append(record)

    distinct_names = sorted(by_display.keys())
    if len(distinct_names) < 2:
        return 0

    known_canonicals = {
        name
        for name in (
            list(session.scalars(select(Vendor.canonical_name)).all())
            + list(session.scalars(select(Customer.canonical_name)).all())
        )
        if name
    }

    adjacency: dict[str, set[str]] = defaultdict(set)
    pair_scores: dict[tuple[str, str], int] = {}
    for idx, first in enumerate(distinct_names):
        for second in distinct_names[idx + 1 :]:
            score = _alias_similarity(first, second)
            if score is not None:
                adjacency[first].add(second)
                adjacency[second].add(first)
                pair_scores[(first, second)] = score

    visited: set[str] = set()
    created = 0
    for name in distinct_names:
        if name in visited or name not in adjacency:
            continue
        component: list[str] = []
        stack = [name]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            component.append(current)
            stack.extend(sorted(adjacency[current] - visited))
        component.sort()
        if len(component) < 2:
            continue

        # Prefer a known canonical vendor/customer name, then highest frequency, then shortest clean name.
        canonical = min(
            component,
            key=lambda candidate: (
                0 if candidate in known_canonicals else 1,
                -len(by_display[candidate]),
                len(candidate),
                candidate.casefold(),
            ),
        )
        variants = [variant for variant in component if variant != canonical]
        target_records = [rec for variant in variants for rec in by_display[variant]]
        canonical_records = by_display[canonical]
        if not target_records:
            continue

        comp_scores = [
            score
            for (a, b), score in pair_scores.items()
            if a in component and b in component
        ]
        confidence = round(sum(comp_scores) / len(comp_scores)) if comp_scores else 88
        fingerprint = f"alias_group:{canonical.casefold()}:{'|'.join(v.casefold() for v in variants)}"
        links = [(rec.id, "canonical") for rec in canonical_records[:5]] + [
            (rec.id, "alias_target") for rec in target_records
        ]
        added = _register_proposal(
            session,
            seen_fingerprints,
            fingerprint=fingerprint,
            proposal_type="alias_group",
            rule_name="counterparty_alias_similarity",
            confidence=confidence,
            evidence={
                "canonical_suggestion": canonical,
                "variants": variants,
                "variant_counts": {variant: len(by_display[variant]) for variant in component},
                "similarity_scores": comp_scores,
            },
            proposed_change={
                "action": "unify_counterparty_alias",
                "canonical_name": canonical,
                "alias_variants": variants,
                "target_record_ids": [rec.id for rec in target_records],
                "note": "Updates counterparty_normalized only; raw values stay unchanged.",
            },
            record_links=links,
        )
        created += int(added)
    return created


def _description_similarity(desc_a: str, desc_b: str) -> int | None:
    if DIGITS_RE.findall(desc_a) != DIGITS_RE.findall(desc_b):
        return None
    norm_a = NON_WORD_RE.sub(" ", desc_a.casefold()).strip()
    norm_b = NON_WORD_RE.sub(" ", desc_b.casefold()).strip()
    if len(norm_a) < 5 or len(norm_b) < 5:
        return None
    if norm_a == norm_b:
        return 96
    score = max(ratio(norm_a, norm_b), token_sort_ratio(norm_a, norm_b))
    if score >= 88:
        return round(score)
    return None


def _detect_canonical_descriptions(
    session: Session,
    records: list[AccountingRecord],
    seen_fingerprints: set[str],
    duplicate_pairs: set[tuple[int, int]],
) -> int:
    grouped: dict[tuple[str, str], dict[str, list[AccountingRecord]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for record in records:
        display = record.description_normalized or normalize_display_text(record.description_raw)
        if display:
            grouped[(record.record_type, record.account_code or "")][display].append(record)

    created = 0
    for (record_type, account_code), by_desc in sorted(grouped.items()):
        descriptions = sorted(by_desc.keys())
        if len(descriptions) < 2:
            continue
        adjacency: dict[str, set[str]] = defaultdict(set)
        pair_scores: dict[tuple[str, str], int] = {}
        for idx, first in enumerate(descriptions):
            for second in descriptions[idx + 1 :]:
                score = _description_similarity(first, second)
                if score is not None:
                    adjacency[first].add(second)
                    adjacency[second].add(first)
                    pair_scores[(first, second)] = score

        visited: set[str] = set()
        for desc in descriptions:
            if desc in visited or desc not in adjacency:
                continue
            component: list[str] = []
            stack = [desc]
            while stack:
                current = stack.pop()
                if current in visited:
                    continue
                visited.add(current)
                component.append(current)
                stack.extend(sorted(adjacency[current] - visited))
            component.sort()
            if len(component) < 2:
                continue

            canonical = min(
                component,
                key=lambda candidate: (
                    -len(by_desc[candidate]),
                    1 if "-" in candidate else 0,
                    len(candidate),
                    candidate.casefold(),
                ),
            )
            variants = [variant for variant in component if variant != canonical]
            target_records = [rec for variant in variants for rec in by_desc[variant]]
            canonical_records = by_desc[canonical]
            if not target_records:
                continue
            involved_ids = sorted(rec.id for rec in (canonical_records + target_records))
            if len(involved_ids) == 2 and (involved_ids[0], involved_ids[1]) in duplicate_pairs:
                continue

            comp_scores = [
                score
                for (a, b), score in pair_scores.items()
                if a in component and b in component
            ]
            confidence = round(sum(comp_scores) / len(comp_scores)) if comp_scores else 90
            fingerprint = (
                f"canonical_description:{record_type}:{account_code}:"
                f"{canonical.casefold()}:{'|'.join(v.casefold() for v in variants)}"
            )
            links = [(rec.id, "canonical") for rec in canonical_records[:5]] + [
                (rec.id, "description_target") for rec in target_records
            ]
            added = _register_proposal(
                session,
                seen_fingerprints,
                fingerprint=fingerprint,
                proposal_type="canonical_description",
                rule_name="similar_description_label",
                confidence=confidence,
                evidence={
                    "record_type": record_type,
                    "account_code": account_code,
                    "canonical_suggestion": canonical,
                    "variants": variants,
                    "variant_counts": {variant: len(by_desc[variant]) for variant in component},
                },
                proposed_change={
                    "action": "unify_description_label",
                    "canonical_description": canonical,
                    "variant_descriptions": variants,
                    "target_record_ids": [rec.id for rec in target_records],
                    "note": "Updates description_normalized only; raw descriptions stay unchanged.",
                },
                record_links=links,
            )
            created += int(added)
    return created


def _record_flow_role(record: AccountingRecord) -> str:
    ref_upper = (record.reference or "").upper()
    if record.record_type == "refunds" or ref_upper.endswith(("-R", "-REF", "-REFUND")):
        return "refund"
    if record.account_code == "PAYMENT_FEES" or ref_upper.endswith("-FEE"):
        return "fee"
    if record.account_code == "PAYMENT_CLEARING" or ref_upper.endswith(("-SETTLEMENT", "-PAYOUT")):
        return "settlement"
    if record.record_type == "sales":
        return "sale"
    return record.record_type


def _detect_related_record_groups(
    session: Session,
    records: list[AccountingRecord],
    seen_fingerprints: set[str],
) -> int:
    by_order: dict[str, list[AccountingRecord]] = defaultdict(list)
    for record in records:
        if record.related_group_key is not None:
            continue
        base_key = order_group_base(record.reference)
        if base_key:
            by_order[base_key].append(record)

    created = 0
    for base_key, group_records in sorted(by_order.items()):
        if len(group_records) < 2:
            continue
        roles = [_record_flow_role(rec) for rec in group_records]
        if len(set(roles)) < 2:
            continue
        record_ids = sorted(rec.id for rec in group_records)
        fingerprint = f"related_record_group:{base_key}:{','.join(map(str, record_ids))}"
        links = [(rec.id, _record_flow_role(rec)) for rec in group_records]
        added = _register_proposal(
            session,
            seen_fingerprints,
            fingerprint=fingerprint,
            proposal_type="related_record_group",
            rule_name="shared_order_or_payout_reference",
            confidence=95,
            evidence={
                "group_key": base_key,
                "roles": dict(Counter(roles)),
                "references": [rec.reference for rec in group_records],
            },
            proposed_change={
                "action": "group_related_records",
                "group_key": base_key,
                "record_ids": record_ids,
                "note": "Links related order/payout records without altering financial amounts.",
            },
            record_links=links,
        )
        created += int(added)
    return created


def scan(session: Session, entity_type: str | None = None) -> dict[str, int]:
    """Apply safe formatting normalization and create review-required proposals."""

    statement = select(AccountingRecord).where(AccountingRecord.duplicate_of_id.is_(None))
    if entity_type:
        statement = statement.where(AccountingRecord.record_type == entity_type.casefold())
    records = list(session.scalars(statement.order_by(AccountingRecord.id)).all())

    normalizations = _apply_safe_normalizations(session, records)
    seen_fingerprints = _existing_proposal_fingerprints(session)
    exact_proposals = similar_proposals = 0

    by_hash: dict[str, list[AccountingRecord]] = defaultdict(list)
    for record in records:
        by_hash[record.source_hash].append(record)
    for matching_records in by_hash.values():
        if len(matching_records) < 2:
            continue
        keep = matching_records[0]
        for duplicate in matching_records[1:]:
            fingerprint = f"exact_duplicate:{min(keep.id, duplicate.id)}:{max(keep.id, duplicate.id)}"
            created = _register_proposal(
                session,
                seen_fingerprints,
                fingerprint=fingerprint,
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
                proposed_change={
                    "action": "mark_duplicate",
                    "keep_record_id": keep.id,
                    "duplicate_record_id": duplicate.id,
                    "note": "Source rows and financial amounts remain unchanged.",
                },
                record_links=[(keep.id, "keep"), (duplicate.id, "duplicate")],
            )
            exact_proposals += int(created)

    # Conservative near-duplicate rule: same type & amount, within 2 days, high fuzzy text match.
    duplicate_pairs: set[tuple[int, int]] = set()
    for index, first in enumerate(records):
        for second in records[index + 1 :]:
            date_diff = abs((first.occurred_on - second.occurred_on).days)
            if (
                first.record_type != second.record_type
                or first.amount_cents != second.amount_cents
                or date_diff > 2
                or first.source_hash == second.source_hash
            ):
                continue
            desc_a = search_key(first.description_normalized or first.description_raw) or ""
            desc_b = search_key(second.description_normalized or second.description_raw) or ""
            party_a = search_key(first.counterparty_normalized or first.counterparty_raw) or ""
            party_b = search_key(second.counterparty_normalized or second.counterparty_raw) or ""
            description_score = max(ratio(desc_a, desc_b), token_set_ratio(desc_a, desc_b) * 0.95)
            counterparty_score = max(ratio(party_a, party_b), token_set_ratio(party_a, party_b) * 0.95)
            if date_diff > 0 and (description_score < 85 or counterparty_score < 85):
                continue
            confidence = round(((description_score + counterparty_score) / 2) - (date_diff * 4))
            if confidence < 85:
                continue
            duplicate_pairs.add((min(first.id, second.id), max(first.id, second.id)))
            fingerprint = f"possible_duplicate:{min(first.id, second.id)}:{max(first.id, second.id)}"
            created = _register_proposal(
                session,
                seen_fingerprints,
                fingerprint=fingerprint,
                proposal_type="possible_duplicate",
                rule_name="near_duplicate_date_amount_similarity",
                confidence=confidence,
                evidence={
                    "date_first": first.occurred_on.isoformat(),
                    "date_second": second.occurred_on.isoformat(),
                    "date_diff_days": date_diff,
                    "amount_cents": first.amount_cents,
                    "description_similarity": round(description_score, 1),
                    "counterparty_similarity": round(counterparty_score, 1),
                },
                proposed_change={
                    "action": "mark_duplicate",
                    "keep_record_id": first.id,
                    "duplicate_record_id": second.id,
                    "note": "Source rows and financial amounts remain unchanged.",
                },
                record_links=[(first.id, "keep"), (second.id, "duplicate")],
            )
            similar_proposals += int(created)

    alias_proposals = _detect_alias_groups(session, records, seen_fingerprints)
    description_proposals = _detect_canonical_descriptions(
        session, records, seen_fingerprints, duplicate_pairs
    )
    related_proposals = _detect_related_record_groups(session, records, seen_fingerprints)

    return {
        "records_scanned": len(records),
        "automatic_normalizations": normalizations,
        "exact_duplicate_proposals": exact_proposals,
        "possible_duplicate_proposals": similar_proposals,
        "alias_group_proposals": alias_proposals,
        "canonical_description_proposals": description_proposals,
        "related_record_group_proposals": related_proposals,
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
    """Apply an approved cleanup proposal reversibly without altering raw source data."""

    proposal = get_proposal(session, proposal_id)
    if proposal is None:
        raise ValueError(f"Proposal {proposal_id} does not exist.")
    if proposal.status != "pending":
        raise ValueError(f"Proposal {proposal_id} is already {proposal.status}.")

    action = proposal.proposed_change.get("action")
    before_state: list[dict[str, object]] = []
    details: dict[str, object] = {"action": action}

    if action == "mark_duplicate":
        keep_id = int(proposal.proposed_change["keep_record_id"])
        duplicate_id = int(proposal.proposed_change["duplicate_record_id"])
        duplicate = session.get(AccountingRecord, duplicate_id)
        if duplicate is None:
            raise ValueError("The proposed duplicate record no longer exists.")
        before_state.append(
            {
                "record_id": duplicate.id,
                "duplicate_of_id": duplicate.duplicate_of_id,
                "status": duplicate.status,
            }
        )
        duplicate.duplicate_of_id = keep_id
        duplicate.status = "merged_duplicate"
        details.update(
            {
                "keep_record_id": keep_id,
                "duplicate_record_id": duplicate_id,
                "effect": "Marked as duplicate; original source and amounts retained.",
            }
        )
    elif action == "unify_counterparty_alias":
        canonical_name = str(proposal.proposed_change["canonical_name"])
        target_ids = [int(rid) for rid in proposal.proposed_change["target_record_ids"]]
        for record_id in target_ids:
            record = session.get(AccountingRecord, record_id)
            if record is None:
                continue
            before_state.append(
                {
                    "record_id": record.id,
                    "counterparty_normalized": record.counterparty_normalized,
                }
            )
            record.counterparty_normalized = canonical_name
        details.update(
            {
                "canonical_name": canonical_name,
                "updated_record_ids": [item["record_id"] for item in before_state],
                "effect": "Unified counterparty_normalized; raw counterparty values retained.",
            }
        )
    elif action == "unify_description_label":
        canonical_description = str(proposal.proposed_change["canonical_description"])
        target_ids = [int(rid) for rid in proposal.proposed_change["target_record_ids"]]
        for record_id in target_ids:
            record = session.get(AccountingRecord, record_id)
            if record is None:
                continue
            before_state.append(
                {
                    "record_id": record.id,
                    "description_normalized": record.description_normalized,
                }
            )
            record.description_normalized = canonical_description
        details.update(
            {
                "canonical_description": canonical_description,
                "updated_record_ids": [item["record_id"] for item in before_state],
                "effect": "Unified description_normalized; raw descriptions retained.",
            }
        )
    elif action == "group_related_records":
        group_key = str(proposal.proposed_change["group_key"])
        record_ids = [int(rid) for rid in proposal.proposed_change["record_ids"]]
        for record_id in record_ids:
            record = session.get(AccountingRecord, record_id)
            if record is None:
                continue
            before_state.append(
                {
                    "record_id": record.id,
                    "related_group_key": record.related_group_key,
                }
            )
            record.related_group_key = group_key
        details.update(
            {
                "group_key": group_key,
                "grouped_record_ids": [item["record_id"] for item in before_state],
                "effect": "Linked related records under shared group key without altering amounts.",
            }
        )
    else:
        raise ValueError(f"Unsupported proposal action: {action!r}.")

    details["before_state"] = before_state
    proposal.status = "applied"
    proposal.reviewed_at = datetime.now(timezone.utc)
    session.add(
        AuditEvent(
            event_type="proposal_applied",
            entity_type="cleanup_proposal",
            entity_id=proposal.id,
            proposal_id=proposal.id,
            details=details,
        )
    )
    return proposal


def rollback_proposal(
    session: Session, proposal_id: int, reason: str | None = None
) -> CleanupProposal:
    """Revert an applied proposal using its recorded audit snapshot."""

    proposal = get_proposal(session, proposal_id)
    if proposal is None:
        raise ValueError(f"Proposal {proposal_id} does not exist.")
    if proposal.status != "applied":
        raise ValueError(
            f"Proposal {proposal_id} cannot be rolled back from status {proposal.status!r}."
        )

    apply_event = session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.proposal_id == proposal.id,
            AuditEvent.event_type == "proposal_applied",
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
    )
    if apply_event is None or "before_state" not in apply_event.details:
        raise ValueError(f"No reversible audit snapshot found for proposal {proposal_id}.")

    before_state = apply_event.details["before_state"]
    restored_ids: list[int] = []
    for snapshot in before_state:
        record = session.get(AccountingRecord, int(snapshot["record_id"]))
        if record is None:
            continue
        for field_name in (
            "duplicate_of_id",
            "status",
            "counterparty_normalized",
            "description_normalized",
            "related_group_key",
        ):
            if field_name in snapshot:
                setattr(record, field_name, snapshot[field_name])
        restored_ids.append(record.id)

    proposal.status = "rolled_back"
    proposal.reviewed_at = datetime.now(timezone.utc)
    if reason:
        proposal.review_reason = reason
    session.add(
        AuditEvent(
            event_type="proposal_rolled_back",
            entity_type="cleanup_proposal",
            entity_id=proposal.id,
            proposal_id=proposal.id,
            details={
                "action": apply_event.details.get("action"),
                "restored_record_ids": restored_ids,
                "reason": reason or "No reason provided.",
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
