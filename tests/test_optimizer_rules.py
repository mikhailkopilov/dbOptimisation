from __future__ import annotations

from datetime import date

from alembic.config import Config
from sqlalchemy import inspect, select

from accounting_db.config import AppSettings, project_root
from accounting_db.db import build_engine, session_scope
from accounting_db.models import (
    AccountingRecord,
    AuditEvent,
    CleanupProposal,
    Customer,
    Vendor,
)
from accounting_db.normalization import canonical_json_hash, search_key
from accounting_db.services.optimizer import reject_proposal, scan
from alembic import command


def test_safe_normalizations_handle_casing_emails_empty_markers_and_are_idempotent(seeded_settings):
    with session_scope(seeded_settings) as session:
        first_scan = scan(session)
        assert first_scan["automatic_normalizations"] >= 3

        # ALL-CAPS vendor normalized safely while preserving GmbH and raw text.
        dirty_exp = session.scalar(
            select(AccountingRecord).where(AccountingRecord.counterparty_raw == "  NORDHANDEL  GMBH ")
        )
        assert dirty_exp is not None
        assert dirty_exp.counterparty_normalized == "Nordhandel GmbH"
        assert dirty_exp.counterparty_raw == "  NORDHANDEL  GMBH "

        # Vendor and customer emails normalized safely.
        vendor = session.scalar(select(Vendor).where(Vendor.external_id == "V-001"))
        customer = session.scalar(select(Customer).where(Customer.external_id == "C-001"))
        assert vendor is not None and vendor.email == "billing@nordhandel-demo.de"
        assert customer is not None and customer.email == "anna.beispiel@example.de"

        # Audit log records automatic normalizations.
        norm_events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "automatic_normalization")
        ).all()
        assert len(norm_events) == first_scan["automatic_normalizations"]

        # Re-scanning is idempotent: no duplicate normalizations or proposals.
        second_scan = scan(session)
        assert second_scan["automatic_normalizations"] == 0
        assert second_scan["exact_duplicate_proposals"] == 0
        assert second_scan["possible_duplicate_proposals"] == 0
        assert second_scan["alias_group_proposals"] == 0
        assert second_scan["canonical_description_proposals"] == 0
        assert second_scan["related_record_group_proposals"] == 0


def test_scan_detects_all_mvp_proposal_categories_without_false_positives(seeded_settings):
    with session_scope(seeded_settings) as session:
        result = scan(session)
        assert result["exact_duplicate_proposals"] == 1
        assert result["possible_duplicate_proposals"] == 1
        assert result["alias_group_proposals"] == 2
        assert result["canonical_description_proposals"] == 1
        assert result["related_record_group_proposals"] >= 1

        proposals = session.scalars(select(CleanupProposal)).all()
        alias_proposals = [p for p in proposals if p.proposal_type == "alias_group"]
        canonicals = {p.proposed_change["canonical_name"] for p in alias_proposals}
        assert canonicals == {"Nordhandel GmbH", "Packet Express"}

        # Ensure unrelated people sharing a surname are NOT grouped as aliases.
        all_variants = {v for p in alias_proposals for v in p.proposed_change["alias_variants"]}
        assert "Anna Beispiel" not in all_variants
        assert "Lea Beispiel" not in all_variants

        # Canonical description proposal unifies Marketplace service-fee -> Marketplace service fee.
        desc_proposal = next(p for p in proposals if p.proposal_type == "canonical_description")
        assert desc_proposal.proposed_change["canonical_description"] == "Marketplace service fee"
        assert "Marketplace service-fee" in desc_proposal.proposed_change["variant_descriptions"]

        # Related-record group detects the 4-record order flow ORDER-DEMO-9001.
        order_group = next(
            p
            for p in proposals
            if p.proposal_type == "related_record_group"
            and p.proposed_change["group_key"] == "ORDER-DEMO-9001"
        )
        assert len(order_group.proposed_change["record_ids"]) == 4
        assert set(order_group.evidence["roles"].keys()) == {"sale", "fee", "refund", "settlement"}


def test_rejected_proposal_is_not_recreated_and_near_duplicate_window_works(seeded_settings):
    with session_scope(seeded_settings) as session:
        # Add two near-duplicate expenses 1 day apart with same amount and similar description.
        for ext_id, d, desc, ref in (
            ("NEAR-WIN-1", date(2026, 11, 20), "Cloud hosting monthly invoice", "HOST-11"),
            ("NEAR-WIN-2", date(2026, 11, 21), "Cloud hosting monthly inv", "HOST-11-B"),
        ):
            session.add(
                AccountingRecord(
                    record_type="expenses",
                    external_id=ext_id,
                    occurred_on=d,
                    description_raw=desc,
                    counterparty_raw="Nordhandel GmbH",
                    amount_cents=-5900,
                    account_code="OPERATING_EXPENSES",
                    tax_code="DEMO_INPUT_VAT",
                    reference=ref,
                    source_hash=canonical_json_hash(
                        {
                            "record_type": "expenses",
                            "date": d.isoformat(),
                            "description": search_key(desc),
                            "counterparty": "nordhandel gmbh",
                            "amount_cents": -5900,
                            "reference": ref,
                        }
                    ),
                )
            )
        session.flush()

        first = scan(session)
        assert first["possible_duplicate_proposals"] == 2

        near_proposal = session.scalar(
            select(CleanupProposal).where(CleanupProposal.proposal_type == "possible_duplicate")
        )
        assert near_proposal is not None
        reject_proposal(session, near_proposal.id, reason="Distinct invoices")

        second = scan(session)
        assert second["possible_duplicate_proposals"] == 0


def test_alembic_upgrade_and_downgrade_0002_migration(tmp_path):
    settings = AppSettings(database_path=tmp_path / "mig.db")
    cfg = Config(str(project_root() / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)

    command.upgrade(cfg, "head")
    engine = build_engine(settings)
    cols = {c["name"] for c in inspect(engine).get_columns("accounting_records")}
    assert "related_group_key" in cols

    command.downgrade(cfg, "0001_initial_schema")
    cols_after_down = {c["name"] for c in inspect(engine).get_columns("accounting_records")}
    assert "related_group_key" not in cols_after_down

    command.upgrade(cfg, "head")
    cols_after_up = {c["name"] for c in inspect(engine).get_columns("accounting_records")}
    assert "related_group_key" in cols_after_up
