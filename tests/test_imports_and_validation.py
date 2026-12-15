from __future__ import annotations

from openpyxl import Workbook
from sqlalchemy import select

from accounting_db.db import session_scope
from accounting_db.models import (
    AccountingRecord,
    AuditEvent,
    PayRun,
    ValidationIssue,
    VatRecord,
)
from accounting_db.services.importing import import_spreadsheet
from accounting_db.services.optimizer import scan
from accounting_db.services.validation import validate_records


def test_multisheet_xlsx_auto_selects_matching_sheet(seeded_settings, tmp_path):
    workbook_path = tmp_path / "template_filled.xlsx"
    wb = Workbook()
    readme = wb.active
    readme.title = "Read me"
    readme.append(["Step", "Instruction"])
    readme.append(["1", "Demo instructions"])

    expenses_sheet = wb.create_sheet("Expenses")
    expenses_sheet.append(
        [
            "external_id",
            "date",
            "description",
            "counterparty",
            "amount",
            "currency",
            "tax_code",
            "account_code",
            "reference",
        ]
    )
    expenses_sheet.append(
        [
            "XLSX-EXP-1",
            "15.11.2026",
            "  Label   printer rolls ",
            "  Nordhandel  GmbH ",
            "-39,90",
            "EUR",
            "DEMO_INPUT_VAT",
            "OPERATING_EXPENSES",
            "INV-9901",
        ]
    )
    wb.save(workbook_path)

    with session_scope(seeded_settings) as session:
        result = import_spreadsheet(session, "expenses", workbook_path)
        assert result.rows_read == 1
        assert result.records_created == 1
        assert result.errors == 0

    # Raw values remain untouched until optimize scan runs logged normalization.
    with session_scope(seeded_settings) as session:
        record = session.scalar(
            select(AccountingRecord).where(AccountingRecord.external_id == "XLSX-EXP-1")
        )
        assert record is not None
        assert record.description_raw == "  Label   printer rolls "
        assert record.counterparty_raw == "  Nordhandel  GmbH "
        assert record.description_normalized is None
        assert record.amount_cents == -3990

        scan_result = scan(session, entity_type="expenses")
        assert scan_result["automatic_normalizations"] >= 1
        session.refresh(record)
        assert record.description_normalized == "Label printer rolls"
        assert record.counterparty_normalized == "Nordhandel GmbH"
        assert record.description_raw == "  Label   printer rolls "
        audit = session.scalar(
            select(AuditEvent).where(
                AuditEvent.event_type == "automatic_normalization",
                AuditEvent.entity_id == record.id,
            )
        )
        assert audit is not None


def test_payroll_import_validates_and_persists_pay_runs(seeded_settings, tmp_path):
    csv_path = tmp_path / "payroll.csv"
    csv_path.write_text(
        "external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference,"
        "employee_external_id,gross_pay,deductions,employer_contributions,net_pay\n"
        "PAY-IMP-1,2026-12-28,December payroll,Lea Beispiel,-2200.00,EUR,,PAYROLL_EXPENSE,PR-12,"
        "E-001,3000.00,800.00,600.00,2200.00\n"
        "PAY-IMP-BAD,2026-12-28,Broken payroll,Jonas Muster,-1500.00,EUR,,PAYROLL_EXPENSE,PR-12B,"
        "E-002,3000.00,800.00,600.00,1500.00\n"
        "PAY-IMP-WARN,2026-12-28,Adjusted payout,Jonas Muster,-2100.00,EUR,,PAYROLL_EXPENSE,PR-12W,"
        "E-002,3000.00,800.00,600.00,2200.00\n",
        encoding="utf-8",
    )

    with session_scope(seeded_settings) as session:
        result = import_spreadsheet(session, "payroll", csv_path)
        assert result.rows_read == 3
        assert result.records_created == 2
        assert result.errors == 1
        assert result.warnings == 1
        issue_codes = {issue.code for issue in result.issues}
        assert "payroll_net_mismatch" in issue_codes
        assert "payroll_amount_net_mismatch" in issue_codes

    with session_scope(seeded_settings) as session:
        rec = session.scalar(select(AccountingRecord).where(AccountingRecord.external_id == "PAY-IMP-1"))
        assert rec is not None
        pay_run = session.scalar(select(PayRun).where(PayRun.source_record_id == rec.id))
        assert pay_run is not None
        assert pay_run.gross_pay_cents == 300000
        assert pay_run.deductions_cents == 80000
        assert pay_run.net_pay_cents == 220000


def test_vat_import_validates_period_and_tax_amount(seeded_settings, tmp_path):
    csv_path = tmp_path / "vat.csv"
    csv_path.write_text(
        "external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference,"
        "taxable_amount,tax_amount,vat_period\n"
        "VAT-IMP-1,2026-12-10,Q4 output VAT,Finanzamt Demo,190.00,EUR,DEMO_VAT_STANDARD,VAT_OUTPUT,UST-Q4,"
        "1000.00,190.00,2026-Q4\n"
        "VAT-IMP-WARN,2026-12-11,VAT rate mismatch,Finanzamt Demo,150.00,EUR,DEMO_VAT_STANDARD,VAT_OUTPUT,UST-Q4B,"
        "1000.00,150.00,2026-12\n"
        "VAT-IMP-BAD,2026-12-12,Bad VAT period,Finanzamt Demo,19.00,EUR,DEMO_VAT_STANDARD,VAT_OUTPUT,UST-BAD,"
        "100.00,19.00,2026-13\n",
        encoding="utf-8",
    )

    with session_scope(seeded_settings) as session:
        result = import_spreadsheet(session, "vat", csv_path)
        assert result.rows_read == 3
        assert result.records_created == 2
        assert result.errors == 1
        assert result.warnings == 1
        issue_codes = {issue.code for issue in result.issues}
        assert "invalid_vat_period" in issue_codes
        assert "vat_tax_amount_mismatch" in issue_codes

    with session_scope(seeded_settings) as session:
        rec = session.scalar(select(AccountingRecord).where(AccountingRecord.external_id == "VAT-IMP-1"))
        assert rec is not None
        vat_rec = session.scalar(select(VatRecord).where(VatRecord.source_record_id == rec.id))
        assert vat_rec is not None
        assert vat_rec.taxable_amount_cents == 100000
        assert vat_rec.tax_amount_cents == 19000


def test_validate_detects_mismatched_tax_code_and_conflicting_references(seeded_settings, tmp_path):
    csv_path = tmp_path / "sales_issues.csv"
    csv_path.write_text(
        "external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference\n"
        "SALE-CONF-1,2026-12-01,Order conflict A,Customer A,50.00,EUR,DEMO_INPUT_VAT,SALES_REVENUE,SHARED-REF-1\n"
        "SALE-CONF-2,2026-12-02,Order conflict B,Customer B,50.00,EUR,DEMO_VAT_STANDARD,SALES_REVENUE,SHARED-REF-1\n"
        "SALE-NOCP-3,2026-12-03,Missing counterparty,-,20.00,EUR,DEMO_VAT_STANDARD,SALES_REVENUE,REF-3\n",
        encoding="utf-8",
    )

    with session_scope(seeded_settings) as session:
        import_result = import_spreadsheet(session, "sales", csv_path)
        assert import_result.records_created == 3
        val_result = validate_records(session)
        assert val_result["errors"] == 0
        assert val_result["warnings"] >= 4
        codes = set(
            session.scalars(select(ValidationIssue.code).where(ValidationIssue.record_id.is_not(None))).all()
        )
        assert "tax_code_type_mismatch" in codes
        assert "conflicting_reference" in codes
        assert "missing_counterparty" in codes
