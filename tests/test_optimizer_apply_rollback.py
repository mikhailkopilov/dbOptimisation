from __future__ import annotations

import json

import pytest
from openpyxl import load_workbook
from sqlalchemy import select
from typer.testing import CliRunner

from accounting_db.cli import app
from accounting_db.db import session_scope
from accounting_db.models import AccountingRecord, AuditEvent, CleanupProposal
from accounting_db.services.exporting import export_cleaned_data
from accounting_db.services.optimizer import apply_proposal, rollback_proposal, scan

runner = CliRunner(env={"COLUMNS": "140"})


def test_apply_and_rollback_all_proposal_types_preserve_source_values(seeded_settings, tmp_path):
    with session_scope(seeded_settings) as session:
        scan(session)
        proposals = list(session.scalars(select(CleanupProposal).order_by(CleanupProposal.id)).all())

        dup_prop = next(p for p in proposals if p.proposal_type == "exact_duplicate")
        alias_prop = next(
            p
            for p in proposals
            if p.proposal_type == "alias_group"
            and p.proposed_change["canonical_name"] == "Packet Express"
        )
        desc_prop = next(p for p in proposals if p.proposal_type == "canonical_description")
        group_prop = next(
            p
            for p in proposals
            if p.proposal_type == "related_record_group"
            and p.proposed_change["group_key"] == "ORDER-DEMO-9001"
        )

        # 1. Apply exact duplicate
        dup_id = int(dup_prop.proposed_change["duplicate_record_id"])
        apply_proposal(session, dup_prop.id)
        dup_rec = session.get(AccountingRecord, dup_id)
        assert dup_rec is not None and dup_rec.status == "merged_duplicate"

        # 2. Apply alias group
        alias_target_ids = [int(i) for i in alias_prop.proposed_change["target_record_ids"]]
        raw_before_alias = {
            rid: session.get(AccountingRecord, rid).counterparty_raw for rid in alias_target_ids
        }
        norm_before_alias = {
            rid: session.get(AccountingRecord, rid).counterparty_normalized for rid in alias_target_ids
        }
        apply_proposal(session, alias_prop.id)
        for rid in alias_target_ids:
            rec = session.get(AccountingRecord, rid)
            assert rec.counterparty_normalized == "Packet Express"
            assert rec.counterparty_raw == raw_before_alias[rid]

        # 3. Apply canonical description
        desc_target_ids = [int(i) for i in desc_prop.proposed_change["target_record_ids"]]
        raw_before_desc = {
            rid: session.get(AccountingRecord, rid).description_raw for rid in desc_target_ids
        }
        norm_before_desc = {
            rid: session.get(AccountingRecord, rid).description_normalized for rid in desc_target_ids
        }
        apply_proposal(session, desc_prop.id)
        for rid in desc_target_ids:
            rec = session.get(AccountingRecord, rid)
            assert rec.description_normalized == "Marketplace service fee"
            assert rec.description_raw == raw_before_desc[rid]

        # 4. Apply related-record group
        group_ids = [int(i) for i in group_prop.proposed_change["record_ids"]]
        apply_proposal(session, group_prop.id)
        for rid in group_ids:
            assert session.get(AccountingRecord, rid).related_group_key == "ORDER-DEMO-9001"

        # Export while applied and verify cleaned data, original columns, related group, and JSON audit log.
        out_xlsx = tmp_path / "applied_export.xlsx"
        export_cleaned_data(session, out_xlsx)

        # Now roll back all 4 proposals and verify exact pre-apply restoration.
        for prop in (dup_prop, alias_prop, desc_prop, group_prop):
            rollback_proposal(session, prop.id, reason="Test rollback")
            assert prop.status == "rolled_back"

        assert dup_rec.status == "active"
        assert dup_rec.duplicate_of_id is None
        for rid in alias_target_ids:
            rec = session.get(AccountingRecord, rid)
            assert rec.counterparty_normalized == norm_before_alias[rid]
            assert rec.counterparty_raw == raw_before_alias[rid]
        for rid in desc_target_ids:
            rec = session.get(AccountingRecord, rid)
            assert rec.description_normalized == norm_before_desc[rid]
            assert rec.description_raw == raw_before_desc[rid]
        for rid in group_ids:
            assert session.get(AccountingRecord, rid).related_group_key is None

        rollback_events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "proposal_rolled_back")
        ).all()
        assert len(rollback_events) == 4

        # Double rollback must fail cleanly.
        with pytest.raises(ValueError, match="cannot be rolled back"):
            rollback_proposal(session, dup_prop.id)

    wb = load_workbook(out_xlsx, read_only=True, data_only=True)
    try:
        cleaned = wb["Cleaned data"]
        rows = list(cleaned.iter_rows(values_only=True))
        headers = list(rows[0])
        assert "Related group" in headers
        assert "Original description" in headers
        assert "Original counterparty" in headers
        group_col = headers.index("Related group")
        ext_col = headers.index("External ID")
        ext_ids = {row[ext_col] for row in rows[1:]}
        assert "EXP-DUP-B" not in ext_ids
        grouped_rows = [row for row in rows[1:] if row[group_col] == "ORDER-DEMO-9001"]
        assert len(grouped_rows) == 4

        audit_rows = list(wb["Audit log"].iter_rows(values_only=True))
        details_col = list(audit_rows[0]).index("Details")
        parsed = json.loads(audit_rows[-1][details_col])
        assert isinstance(parsed, dict)
    finally:
        wb.close()


def test_cli_optimize_rollback_flow(tmp_path):
    db = tmp_path / "rb.db"
    assert runner.invoke(app, ["--db", str(db), "seed", "--months", "3"]).exit_code == 0
    assert runner.invoke(app, ["--db", str(db), "optimize", "scan"]).exit_code == 0
    assert runner.invoke(app, ["--db", str(db), "optimize", "apply", "1", "--yes"]).exit_code == 0

    no_yes = runner.invoke(app, ["--db", str(db), "optimize", "rollback", "1"])
    assert no_yes.exit_code == 1
    assert "--yes" in no_yes.output

    rb_ok = runner.invoke(
        app, ["--db", str(db), "optimize", "rollback", "1", "--yes", "--reason", "Re-checking invoice"]
    )
    assert rb_ok.exit_code == 0, rb_ok.output
    assert "Rolled back proposal 1" in rb_ok.output

    audit = runner.invoke(app, ["--db", str(db), "report", "audit-log", "--proposal", "1"])
    assert audit.exit_code == 0, audit.output
    assert "proposal_rolled_back" in audit.output
