from __future__ import annotations

from sqlalchemy import func, select

from accounting_db.db import session_scope
from accounting_db.models import (
    Account,
    AccountingRecord,
    AuditEvent,
    CleanupProposal,
    ImportRow,
    JournalEntry,
    Product,
    ValidationIssue,
)
from accounting_db.services.exporting import export_cleaned_data
from accounting_db.services.importing import import_spreadsheet
from accounting_db.services.optimizer import apply_proposal, scan


def test_seeded_journal_entries_balance(seeded_settings):
    with session_scope(seeded_settings) as session:
        entries = session.scalars(select(JournalEntry)).all()
        assert entries
        for entry in entries:
            debit_total = sum(line.debit_cents for line in entry.lines)
            credit_total = sum(line.credit_cents for line in entry.lines)
            assert debit_total == credit_total


def test_scan_and_apply_preserve_source_record(seeded_settings):
    with session_scope(seeded_settings) as session:
        result = scan(session)
        assert result["exact_duplicate_proposals"] == 1
        proposal = session.scalar(select(CleanupProposal).where(CleanupProposal.status == "pending"))
        assert proposal is not None
        duplicate_id = proposal.proposed_change["duplicate_record_id"]
        original = session.get(AccountingRecord, duplicate_id)
        assert original is not None
        original_description = original.description_raw
        apply_proposal(session, proposal.id)

    with session_scope(seeded_settings) as session:
        duplicate = session.get(AccountingRecord, duplicate_id)
        assert duplicate is not None
        assert duplicate.description_raw == original_description
        assert duplicate.status == "merged_duplicate"
        assert duplicate.duplicate_of_id is not None
        assert session.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == "proposal_applied")
        ) == 1


def test_import_retains_invalid_source_rows(seeded_settings, tmp_path):
    source = tmp_path / "expenses.csv"
    source.write_text(
        "external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference\n"
        "IMP-001,2026-12-01,Packaging purchase,BoxCo,-21.50,EUR,DEMO_INPUT_VAT,OPERATING_EXPENSES,BOX-1\n"
        "IMP-002,not-a-date,,,EUR,DEMO_INPUT_VAT,OPERATING_EXPENSES,BOX-2\n",
        encoding="utf-8",
    )
    with session_scope(seeded_settings) as session:
        result = import_spreadsheet(session, "expenses", source)
        assert result.rows_read == 2
        assert result.records_created == 1
        assert result.errors >= 1

    with session_scope(seeded_settings) as session:
        rows = session.scalars(select(ImportRow).order_by(ImportRow.row_number)).all()
        assert len(rows) == 2
        assert rows[0].validation_status == "valid"
        assert rows[1].validation_status == "invalid"
        assert session.scalar(select(func.count()).select_from(ValidationIssue)) >= 1
        assert session.scalar(
            select(func.count()).select_from(AccountingRecord).where(
                AccountingRecord.external_id == "IMP-001"
            )
        ) == 1


def test_export_contains_required_sheets(seeded_settings, tmp_path):
    output = tmp_path / "cleaned-data.xlsx"
    with session_scope(seeded_settings) as session:
        scan(session)
        export_cleaned_data(session, output)

    from openpyxl import load_workbook

    workbook = load_workbook(output, read_only=True, data_only=True)
    assert workbook.sheetnames == ["Cleaned data", "Unresolved issues", "Audit log"]
    assert workbook["Cleaned data"].max_row > 1


def test_reference_imports_create_accounts_and_products(settings, tmp_path):
    accounts = tmp_path / "accounts.csv"
    accounts.write_text(
        "account_code,account_name,account_type,active\n"
        "TEST_BANK,Test bank account,asset,true\n",
        encoding="utf-8",
    )
    products = tmp_path / "products.csv"
    products.write_text(
        "external_id,sku,product_name,active\n"
        "P-001,TEST-SKU,Test product,true\n",
        encoding="utf-8",
    )

    with session_scope(settings) as session:
        account_result = import_spreadsheet(session, "accounts", accounts)
        product_result = import_spreadsheet(session, "products", products)
        assert account_result.records_created == 1
        assert product_result.records_created == 1

    with session_scope(settings) as session:
        assert session.scalar(select(AccountingRecord).where(AccountingRecord.external_id == "P-001")) is None
        assert session.scalar(select(Account).where(Account.code == "TEST_BANK")) is not None
        assert session.scalar(select(Product).where(Product.sku == "TEST-SKU")) is not None


def test_seed_uses_canonical_record_types_and_creates_cleanup_cases(seeded_settings):
    with session_scope(seeded_settings) as session:
        record_types = set(session.scalars(select(AccountingRecord.record_type)).all())
        assert record_types == {"sales", "expenses", "inventory", "refunds", "payroll"}
        result = scan(session)
        assert result["exact_duplicate_proposals"] == 1
        assert result["possible_duplicate_proposals"] == 1
