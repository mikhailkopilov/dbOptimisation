"""SQLAlchemy models for the local accounting-data cleanup MVP.

Original spreadsheet rows remain immutable in ``ImportRow``. ``AccountingRecord``
holds the searchable working representation, and every reviewable cleanup action
is retained in proposal and audit tables.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all ORM models."""


class TimestampMixin:
    """Creation timestamp shared by auditable tables."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Account(Base, TimestampMixin):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    account_type: Mapped[str] = mapped_column(String(40), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    journal_lines: Mapped[list[JournalLine]] = relationship(back_populates="account")


class TaxCode(Base, TimestampMixin):
    __tablename__ = "tax_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(200))
    rate: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False)
    tax_type: Mapped[str] = mapped_column(String(40), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Vendor(Base, TimestampMixin):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    raw_name: Mapped[str] = mapped_column(String(255))
    canonical_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Customer(Base, TimestampMixin):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    raw_name: Mapped[str] = mapped_column(String(255))
    canonical_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Employee(Base, TimestampMixin):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True)
    raw_name: Mapped[str] = mapped_column(String(255))
    canonical_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Product(Base, TimestampMixin):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    raw_name: Mapped[str] = mapped_column(String(255))
    canonical_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_name: Mapped[str] = mapped_column(String(255), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ImportBatch(Base, TimestampMixin):
    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_type: Mapped[str] = mapped_column(String(40), index=True)
    source_name: Mapped[str] = mapped_column(String(500))
    file_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(30), default="imported", nullable=False)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    rows: Mapped[list[ImportRow]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class ImportRow(Base, TimestampMixin):
    __tablename__ = "import_rows"
    __table_args__ = (UniqueConstraint("batch_id", "row_number", name="uq_import_row_position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id"), index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    entity_type: Mapped[str] = mapped_column(String(40), index=True)
    external_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    normalized_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    row_hash: Mapped[str] = mapped_column(String(64), index=True)
    validation_status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)

    batch: Mapped[ImportBatch] = relationship(back_populates="rows")
    records: Mapped[list[AccountingRecord]] = relationship(back_populates="import_row")
    validation_issues: Mapped[list[ValidationIssue]] = relationship(
        back_populates="import_row", cascade="all, delete-orphan"
    )


class AccountingRecord(Base, TimestampMixin):
    """A searchable working record imported from a spreadsheet or generated for demo use."""

    __tablename__ = "accounting_records"
    __table_args__ = (
        UniqueConstraint("record_type", "external_id", name="uq_record_type_external_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    import_row_id: Mapped[int | None] = mapped_column(ForeignKey("import_rows.id"), nullable=True)
    record_type: Mapped[str] = mapped_column(String(40), index=True)
    external_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    occurred_on: Mapped[date] = mapped_column(Date, index=True)
    description_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    description_normalized: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    counterparty_raw: Mapped[str | None] = mapped_column(String(255), nullable=True)
    counterparty_normalized: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="EUR", nullable=False)
    tax_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    account_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(30), default="active", nullable=False)
    duplicate_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounting_records.id"), nullable=True, index=True
    )
    related_group_key: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)

    import_row: Mapped[ImportRow | None] = relationship(back_populates="records")
    duplicate_of: Mapped[AccountingRecord | None] = relationship(
        remote_side="AccountingRecord.id", foreign_keys=[duplicate_of_id]
    )
    journal_entries: Mapped[list[JournalEntry]] = relationship(back_populates="source_record")


class JournalEntry(Base, TimestampMixin):
    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounting_records.id"), nullable=True
    )
    occurred_on: Mapped[date] = mapped_column(Date, index=True)
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="draft", nullable=False)

    source_record: Mapped[AccountingRecord | None] = relationship(back_populates="journal_entries")
    lines: Mapped[list[JournalLine]] = relationship(
        back_populates="journal_entry", cascade="all, delete-orphan"
    )


class JournalLine(Base, TimestampMixin):
    __tablename__ = "journal_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    journal_entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    tax_code_id: Mapped[int | None] = mapped_column(ForeignKey("tax_codes.id"), nullable=True)
    debit_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    credit_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    journal_entry: Mapped[JournalEntry] = relationship(back_populates="lines")
    account: Mapped[Account] = relationship(back_populates="journal_lines")


class VatPeriod(Base, TimestampMixin):
    __tablename__ = "vat_periods"

    id: Mapped[int] = mapped_column(primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_end: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(30), default="open", nullable=False)


class VatRecord(Base, TimestampMixin):
    __tablename__ = "vat_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_record_id: Mapped[int | None] = mapped_column(ForeignKey("accounting_records.id"), nullable=True)
    vat_period_id: Mapped[int | None] = mapped_column(ForeignKey("vat_periods.id"), nullable=True)
    tax_code_id: Mapped[int | None] = mapped_column(ForeignKey("tax_codes.id"), nullable=True)
    taxable_amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tax_amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    record_kind: Mapped[str] = mapped_column(String(40), nullable=False)


class PayrollPeriod(Base, TimestampMixin):
    __tablename__ = "payroll_periods"

    id: Mapped[int] = mapped_column(primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, index=True)
    period_end: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(30), default="draft", nullable=False)


class PayRun(Base, TimestampMixin):
    __tablename__ = "pay_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    payroll_period_id: Mapped[int] = mapped_column(ForeignKey("payroll_periods.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    source_record_id: Mapped[int | None] = mapped_column(ForeignKey("accounting_records.id"), nullable=True)
    gross_pay_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deductions_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    employer_contributions_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    net_pay_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="draft", nullable=False)


class ValidationIssue(Base, TimestampMixin):
    __tablename__ = "validation_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_row_id: Mapped[int | None] = mapped_column(ForeignKey("import_rows.id"), nullable=True)
    record_id: Mapped[int | None] = mapped_column(ForeignKey("accounting_records.id"), nullable=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)
    code: Mapped[str] = mapped_column(String(80), index=True)
    message: Mapped[str] = mapped_column(Text)
    field_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    import_row: Mapped[ImportRow | None] = relationship(back_populates="validation_issues")


class CleanupProposal(Base, TimestampMixin):
    __tablename__ = "cleanup_proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_type: Mapped[str] = mapped_column(String(60), index=True)
    status: Mapped[str] = mapped_column(String(30), default="pending", index=True)
    rule_name: Mapped[str] = mapped_column(String(120))
    confidence: Mapped[int] = mapped_column(Integer)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    proposed_change: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    records: Mapped[list[ProposalRecord]] = relationship(
        back_populates="proposal", cascade="all, delete-orphan"
    )


class ProposalRecord(Base):
    __tablename__ = "proposal_records"
    __table_args__ = (UniqueConstraint("proposal_id", "record_id", name="uq_proposal_record"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("cleanup_proposals.id"), index=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("accounting_records.id"), index=True)
    role: Mapped[str] = mapped_column(String(30), nullable=False)

    proposal: Mapped[CleanupProposal] = relationship(back_populates="records")
    record: Mapped[AccountingRecord] = relationship()


class AuditEvent(Base, TimestampMixin):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(80), index=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proposal_id: Mapped[int | None] = mapped_column(ForeignKey("cleanup_proposals.id"), nullable=True)
    actor: Mapped[str] = mapped_column(String(100), default="local-user", nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
