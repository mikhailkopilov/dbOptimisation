"""Deterministic mock accounting data for the local MVP."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from accounting_db.models import (
    Account,
    AccountingRecord,
    Customer,
    Employee,
    JournalEntry,
    JournalLine,
    PayrollPeriod,
    PayRun,
    Product,
    TaxCode,
    VatPeriod,
    VatRecord,
    Vendor,
)
from accounting_db.normalization import canonical_json_hash, search_key

DEMO_END = date(2026, 12, 1)

DEMO_ACCOUNTS = [
    ("BANK", "Business bank account", "asset"),
    ("PAYMENT_CLEARING", "Payment provider clearing", "asset"),
    ("INVENTORY", "Inventory", "asset"),
    ("SALES_REVENUE", "Online sales revenue", "revenue"),
    ("REFUNDS", "Sales refunds", "expense"),
    ("OPERATING_EXPENSES", "Operating expenses", "expense"),
    ("PAYROLL_EXPENSE", "Payroll expense", "expense"),
    ("VAT_OUTPUT", "Output VAT", "liability"),
    ("VAT_INPUT", "Input VAT", "asset"),
    ("PAYROLL_LIABILITY", "Payroll liabilities", "liability"),
]


def _month_at_offset(months_back: int) -> date:
    year = DEMO_END.year
    month = DEMO_END.month - months_back
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1)


def _record_hash(
    record_type: str,
    occurred_on: date,
    description: str,
    counterparty: str | None,
    amount_cents: int,
    reference: str | None,
) -> str:
    # External IDs are intentionally excluded: identical content with different IDs is a proposal.
    return canonical_json_hash(
        {
            "record_type": record_type,
            "date": occurred_on.isoformat(),
            "description": search_key(description),
            "counterparty": search_key(counterparty),
            "amount_cents": amount_cents,
            "reference": reference or "",
        }
    )


def _add_record(
    session: Session,
    *,
    record_type: str,
    external_id: str,
    occurred_on: date,
    description: str,
    counterparty: str | None,
    amount_cents: int,
    account_code: str,
    tax_code: str | None = None,
    reference: str | None = None,
) -> AccountingRecord:
    record = AccountingRecord(
        record_type=record_type,
        external_id=external_id,
        occurred_on=occurred_on,
        description_raw=description,
        counterparty_raw=counterparty,
        amount_cents=amount_cents,
        account_code=account_code,
        tax_code=tax_code,
        reference=reference,
        source_hash=_record_hash(
            record_type, occurred_on, description, counterparty, amount_cents, reference
        ),
    )
    session.add(record)
    session.flush()
    return record


def _add_balanced_entry(
    session: Session,
    record: AccountingRecord,
    debit_account: Account,
    credit_account: Account,
) -> None:
    amount = abs(record.amount_cents)
    entry = JournalEntry(
        source_record_id=record.id,
        occurred_on=record.occurred_on,
        reference=record.external_id,
        description=record.description_raw or record.record_type,
        status="posted",
    )
    entry.lines = [
        JournalLine(account_id=debit_account.id, debit_cents=amount, credit_cents=0),
        JournalLine(account_id=credit_account.id, debit_cents=0, credit_cents=amount),
    ]
    session.add(entry)


def seed_database(session: Session, months: int = 12) -> dict[str, int]:
    """Populate a deterministic demo business with intentionally dirty source values."""

    if months < 1 or months > 36:
        raise ValueError("Months must be between 1 and 36 for the demo dataset.")
    if session.scalar(select(Account.id).limit(1)) is not None:
        raise ValueError("The database already contains data. Use --reset to replace demo data.")

    accounts = {
        code: Account(code=code, name=name, account_type=account_type)
        for code, name, account_type in DEMO_ACCOUNTS
    }
    session.add_all(accounts.values())
    session.add_all(
        [
            TaxCode(code="DEMO_VAT_STANDARD", label="Demo VAT rate A", rate=0.19, tax_type="output"),
            TaxCode(code="DEMO_VAT_REDUCED", label="Demo VAT rate B", rate=0.07, tax_type="output"),
            TaxCode(code="DEMO_INPUT_VAT", label="Demo input VAT", rate=0.19, tax_type="input"),
        ]
    )
    session.add_all(
        [
            Vendor(
                external_id="V-001",
                raw_name="Nordhandel GmbH",
                canonical_name="Nordhandel GmbH",
                normalized_name="nordhandel gmbh",
            ),
            Vendor(
                external_id="V-002",
                raw_name="Packet Express",
                canonical_name="Packet Express",
                normalized_name="packet express",
            ),
        ]
    )
    session.add_all(
        [
            Customer(
                external_id="C-001",
                raw_name="Anna Beispiel",
                canonical_name="Anna Beispiel",
                normalized_name="anna beispiel",
            ),
            Customer(
                external_id="C-002",
                raw_name="Max Mustermann",
                canonical_name="Max Mustermann",
                normalized_name="max mustermann",
            ),
        ]
    )
    employee = Employee(
        external_id="E-001",
        raw_name="Lea Beispiel",
        canonical_name="Lea Beispiel",
        normalized_name="lea beispiel",
    )
    session.add(employee)
    session.add_all(
        [
            Product(
                sku="MUG-001",
                raw_name="Ceramic coffee mug",
                canonical_name="Ceramic coffee mug",
                normalized_name="ceramic coffee mug",
            ),
            Product(
                sku="TEE-001",
                raw_name="Organic tea assortment",
                canonical_name="Organic tea assortment",
                normalized_name="organic tea assortment",
            ),
        ]
    )
    session.flush()

    records_created = 0
    for offset in range(months - 1, -1, -1):
        month = _month_at_offset(offset)
        month_key = f"{month.year}{month.month:02d}"
        dirty_vendor = "  NORDHANDEL  GMBH " if offset % 4 == 0 else "Nordhandel GmbH"
        dirty_description = (
            "  Marketplace   service fee " if offset % 3 == 0 else "Marketplace service fee"
        )

        sale = _add_record(
            session,
            record_type="sales",
            external_id=f"SALE-{month_key}",
            occurred_on=date(month.year, month.month, 5),
            description=f"Online order payout {month_key}",
            counterparty="Demo Marketplace",
            amount_cents=125_00 + (offset * 300),
            account_code="SALES_REVENUE",
            tax_code="DEMO_VAT_STANDARD",
            reference=f"ORDER-{month_key}",
        )
        _add_balanced_entry(session, sale, accounts["BANK"], accounts["SALES_REVENUE"])

        expense = _add_record(
            session,
            record_type="expense",
            external_id=f"EXP-{month_key}",
            occurred_on=date(month.year, month.month, 10),
            description=dirty_description,
            counterparty=dirty_vendor,
            amount_cents=-18_99,
            account_code="OPERATING_EXPENSES",
            tax_code="DEMO_INPUT_VAT",
            reference=f"FEE-{month_key}",
        )
        _add_balanced_entry(session, expense, accounts["OPERATING_EXPENSES"], accounts["BANK"])

        inventory = _add_record(
            session,
            record_type="inventory",
            external_id=f"INV-{month_key}",
            occurred_on=date(month.year, month.month, 14),
            description="Inventory restock - ceramic mugs",
            counterparty="Nordhandel GmbH",
            amount_cents=-240_00,
            account_code="INVENTORY",
            tax_code="DEMO_INPUT_VAT",
            reference=f"PO-{month_key}",
        )
        _add_balanced_entry(session, inventory, accounts["INVENTORY"], accounts["BANK"])

        refund = _add_record(
            session,
            record_type="refund",
            external_id=f"REF-{month_key}",
            occurred_on=date(month.year, month.month, 18),
            description="Customer refund",
            counterparty="Anna Beispiel",
            amount_cents=-12_50,
            account_code="REFUNDS",
            tax_code="DEMO_VAT_STANDARD",
            reference=f"ORDER-{month_key}-R",
        )
        _add_balanced_entry(session, refund, accounts["REFUNDS"], accounts["BANK"])

        payroll = _add_record(
            session,
            record_type="payroll",
            external_id=f"PAY-{month_key}",
            occurred_on=date(month.year, month.month, 25),
            description="Monthly payroll - Lea Beispiel",
            counterparty="Lea Beispiel",
            amount_cents=-2200_00,
            account_code="PAYROLL_EXPENSE",
            reference=f"PAYRUN-{month_key}",
        )
        _add_balanced_entry(session, payroll, accounts["PAYROLL_EXPENSE"], accounts["BANK"])

        vat_period = VatPeriod(
            period_start=month,
            period_end=date(month.year, month.month, 28),
            status="mock",
        )
        session.add(vat_period)
        session.flush()
        session.add(
            VatRecord(
                source_record_id=sale.id,
                vat_period_id=vat_period.id,
                taxable_amount_cents=sale.amount_cents,
                tax_amount_cents=round(sale.amount_cents * 0.19),
                record_kind="output",
            )
        )
        payroll_period = PayrollPeriod(
            period_start=month,
            period_end=date(month.year, month.month, 28),
            status="mock",
        )
        session.add(payroll_period)
        session.flush()
        session.add(
            PayRun(
                payroll_period_id=payroll_period.id,
                employee_id=employee.id,
                source_record_id=payroll.id,
                gross_pay_cents=3000_00,
                deductions_cents=800_00,
                employer_contributions_cents=600_00,
                net_pay_cents=2200_00,
                status="mock",
            )
        )
        records_created += 5

    # Two distinct external IDs represent the same source event; the optimizer must propose review.
    duplicate_date = DEMO_END
    for suffix in ("A", "B"):
        duplicate = _add_record(
            session,
            record_type="expense",
            external_id=f"EXP-DUP-{suffix}",
            occurred_on=duplicate_date,
            description="Office supplies order",
            counterparty="Nordhandel GmbH",
            amount_cents=-43_20,
            account_code="OPERATING_EXPENSES",
            tax_code="DEMO_INPUT_VAT",
            reference="SUPPLIES-DEMO-001",
        )
        _add_balanced_entry(session, duplicate, accounts["OPERATING_EXPENSES"], accounts["BANK"])
        records_created += 1

    return {"records": records_created, "accounts": len(accounts), "months": months}
