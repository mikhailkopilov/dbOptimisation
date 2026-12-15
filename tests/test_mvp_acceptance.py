"""End-to-end MVP acceptance tests verifying every PROJECT_PLAN.md acceptance criterion."""

from __future__ import annotations

from hashlib import sha256

from openpyxl import load_workbook
from sqlalchemy import func, select
from typer.testing import CliRunner

from accounting_db.cli import app
from accounting_db.config import AppSettings, project_root
from accounting_db.db import session_scope
from accounting_db.models import (
    AccountingRecord,
    AuditEvent,
    CleanupProposal,
    ImportRow,
    PayRun,
    VatRecord,
)

runner = CliRunner(env={"COLUMNS": "140"})


def test_full_mvp_walkthrough_from_clean_checkout(tmp_path):
    db_path = tmp_path / "mvp_walkthrough.db"
    export_path = tmp_path / "mvp_cleaned_export.xlsx"
    samples_dir = project_root() / "samples"
    expenses_csv = samples_dir / "sample_expenses_dirty.csv"
    payroll_csv = samples_dir / "sample_payroll_dirty.csv"
    vat_csv = samples_dir / "sample_vat_dirty.csv"
    expenses_hash_before = sha256(expenses_csv.read_bytes()).hexdigest()

    # 1. Initialize local SQLite database.
    res = runner.invoke(app, ["--db", str(db_path), "init"])
    assert res.exit_code == 0, res.output
    assert db_path.exists()

    # 2. Seed 12 months of German online-shop mock data.
    res = runner.invoke(app, ["--db", str(db_path), "seed", "--months", "12"])
    assert res.exit_code == 0, res.output

    settings = AppSettings(database_path=db_path)
    with session_scope(settings) as session:
        record_types = set(session.scalars(select(AccountingRecord.record_type)).all())
        assert {"sales", "refunds", "expenses", "inventory", "payroll"}.issubset(record_types)
        assert session.scalar(select(func.count()).select_from(VatRecord)) >= 24
        assert session.scalar(select(func.count()).select_from(PayRun)) >= 12

    # 3. Import dirty sample expenses, payroll, and VAT spreadsheets without losing raw rows or altering files.
    for cmd_type, file_path in (
        ("expenses", expenses_csv),
        ("payroll", payroll_csv),
        ("vat", vat_csv),
    ):
        res = runner.invoke(app, ["--db", str(db_path), "import", cmd_type, str(file_path)])
        assert res.exit_code == 0, res.output

    assert sha256(expenses_csv.read_bytes()).hexdigest() == expenses_hash_before

    with session_scope(settings) as session:
        import_rows = session.scalars(select(ImportRow)).all()
        assert len(import_rows) == 11
        invalid_rows = [row for row in import_rows if row.validation_status == "invalid"]
        assert len(invalid_rows) == 4
        for row in invalid_rows:
            assert row.raw_payload  # Source values preserved even on invalid rows.

    # 4. Run validation.
    res = runner.invoke(app, ["--db", str(db_path), "validate"])
    assert res.exit_code == 0, res.output

    # 5. Scan for safe normalizations and review-required proposals.
    res = runner.invoke(app, ["--db", str(db_path), "optimize", "scan"])
    assert res.exit_code == 0, res.output

    with session_scope(settings) as session:
        # No review-required changes applied automatically!
        assert (
            session.scalar(
                select(func.count())
                .select_from(AccountingRecord)
                .where(AccountingRecord.duplicate_of_id.is_not(None))
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(AccountingRecord)
                .where(AccountingRecord.related_group_key.is_not(None))
            )
            == 0
        )
        proposals = list(session.scalars(select(CleanupProposal).order_by(CleanupProposal.id)).all())
        proposal_types = {p.proposal_type for p in proposals}
        assert {
            "exact_duplicate",
            "possible_duplicate",
            "alias_group",
            "canonical_description",
            "related_record_group",
        }.issubset(proposal_types)

        exact_prop_id = next(p.id for p in proposals if p.proposal_type == "exact_duplicate")
        alias_prop_id = next(p.id for p in proposals if p.proposal_type == "alias_group")
        desc_prop_id = next(p.id for p in proposals if p.proposal_type == "canonical_description")
        group_prop_id = next(
            p.id
            for p in proposals
            if p.proposal_type == "related_record_group"
            and p.proposed_change["group_key"] == "ORDER-DEMO-9001"
        )
        near_prop_id = next(p.id for p in proposals if p.proposal_type == "possible_duplicate")

        # Sample imported record with dirty spaces retains raw text after safe normalization.
        samp_exp = session.scalar(
            select(AccountingRecord).where(AccountingRecord.external_id == "SAMP-EXP-001")
        )
        assert samp_exp is not None
        assert samp_exp.description_raw == "  Thermal   shipping labels "
        assert samp_exp.description_normalized == "Thermal shipping labels"
        assert samp_exp.counterparty_raw == "  NORDHANDEL  GMBH "
        assert samp_exp.counterparty_normalized == "Nordhandel GmbH"
        samp_exp_id = samp_exp.id

    # 6. Search by original/normalized description, counterparty, external ID, and show details.
    res = runner.invoke(app, ["--db", str(db_path), "records", "search", "Thermal shipping labels"])
    assert res.exit_code == 0, res.output
    assert "SAMP-EXP-001" in res.output

    res = runner.invoke(app, ["--db", str(db_path), "records", "show", str(samp_exp_id)])
    assert res.exit_code == 0, res.output
    assert "Import source:" in res.output
    assert "Thermal shipping labels" in res.output

    # 7. Inspect, approve, reject, and verify auditability.
    res = runner.invoke(app, ["--db", str(db_path), "optimize", "proposals"])
    assert res.exit_code == 0, res.output
    res = runner.invoke(app, ["--db", str(db_path), "optimize", "show", str(exact_prop_id)])
    assert res.exit_code == 0, res.output
    assert "Evidence:" in res.output

    for pid in (exact_prop_id, alias_prop_id, desc_prop_id, group_prop_id):
        res = runner.invoke(app, ["--db", str(db_path), "optimize", "apply", str(pid), "--yes"])
        assert res.exit_code == 0, res.output

    res = runner.invoke(
        app,
        ["--db", str(db_path), "optimize", "reject", str(near_prop_id), "--reason", "Verified distinct"],
    )
    assert res.exit_code == 0, res.output

    # Verify reports.
    res = runner.invoke(app, ["--db", str(db_path), "report", "data-quality"])
    assert res.exit_code == 0, res.output
    res = runner.invoke(app, ["--db", str(db_path), "report", "audit-log"])
    assert res.exit_code == 0, res.output
    assert "proposal_applied" in res.output
    assert "proposal_rejected" in res.output

    # 8. Export cleaned workbook with cleaned data, unresolved issues, and audit log.
    res = runner.invoke(app, ["--db", str(db_path), "export", "cleaned-data", str(export_path)])
    assert res.exit_code == 0, res.output
    assert export_path.exists()

    wb = load_workbook(export_path, read_only=True, data_only=True)
    try:
        assert wb.sheetnames == ["Cleaned data", "Unresolved issues", "Audit log"]
        assert wb["Cleaned data"].max_row > 60
        assert wb["Unresolved issues"].max_row > 1
        assert wb["Audit log"].max_row > 5
    finally:
        wb.close()

    # 9. Verify rollback restores state and retains complete audit trail.
    res = runner.invoke(
        app,
        ["--db", str(db_path), "optimize", "rollback", str(group_prop_id), "--yes", "--reason", "Audit check"],
    )
    assert res.exit_code == 0, res.output
    with session_scope(settings) as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.event_type == "proposal_rolled_back")
            )
            == 1
        )
