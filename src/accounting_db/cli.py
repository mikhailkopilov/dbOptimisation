"""Typer command-line interface for the accounting-data cleanup MVP."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from accounting_db.config import AppSettings
from accounting_db.db import migrate_database, session_scope
from accounting_db.services.exporting import export_cleaned_data
from accounting_db.services.importing import import_spreadsheet
from accounting_db.services.optimizer import (
    apply_proposal,
    get_proposal,
    list_proposals,
    reject_proposal,
    rollback_proposal,
    scan,
)
from accounting_db.services.reporting import (
    audit_events,
    data_quality_summary,
    get_record_detail,
    search_records,
)
from accounting_db.services.seed import seed_database
from accounting_db.services.validation import validate_records

app = typer.Typer(
    name="accounting",
    help="Local tools for cleaning mock German online-shop accounting data.",
    no_args_is_help=True,
)
records_app = typer.Typer(help="Search imported and demo records.", no_args_is_help=True)
optimize_app = typer.Typer(help="Scan and review cleanup proposals.", no_args_is_help=True)
report_app = typer.Typer(help="View data-quality and audit reports.", no_args_is_help=True)
import_app = typer.Typer(help="Import supported CSV/XLSX data.", no_args_is_help=True)
export_app = typer.Typer(help="Export cleaned data and review information.", no_args_is_help=True)
app.add_typer(records_app, name="records")
app.add_typer(optimize_app, name="optimize")
app.add_typer(report_app, name="report")
app.add_typer(import_app, name="import")
app.add_typer(export_app, name="export")

console = Console()


@dataclass(frozen=True)
class Context:
    settings: AppSettings


def _context(ctx: typer.Context) -> Context:
    if not isinstance(ctx.obj, Context):
        raise RuntimeError("The accounting command context was not initialized.")
    return ctx.obj


def _error(message: str) -> None:
    console.print(f"[red]Error:[/red] {message}")
    raise typer.Exit(code=1)


@app.callback()
def main(
    ctx: typer.Context,
    db: Annotated[
        Path,
        typer.Option("--db", help="Path to the local SQLite database."),
    ] = Path("data/accounting.db"),
) -> None:
    """Set the database location shared by all subcommands."""

    ctx.obj = Context(settings=AppSettings(database_path=db))


@app.command()
def init(ctx: typer.Context) -> None:
    """Create the selected local database and apply schema migrations."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
    except Exception as exc:  # noqa: BLE001 - command boundary converts errors to readable output.
        _error(str(exc))
    console.print(f"[green]Initialized database:[/green] {settings.database_path}")


@app.command()
def seed(
    ctx: typer.Context,
    months: Annotated[int, typer.Option(min=1, max=36, help="Months of deterministic demo data.")] = 12,
    reset: Annotated[
        bool,
        typer.Option("--reset", help="Replace the selected local database before seeding."),
    ] = False,
) -> None:
    """Create demo online-shop records, including intentional cleanup issues."""

    settings = _context(ctx).settings
    if reset and settings.database_path.exists():
        settings.database_path.unlink()
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            result = seed_database(session, months=months, demo_seed=settings.demo_seed)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(
        "[green]Seeded demo data:[/green] "
        f"{result['records']} records across {result['months']} months and {result['accounts']} accounts."
    )


def _import_file(
    ctx: typer.Context,
    source_type: str,
    file_path: Path,
    sheet_name: str | None = None,
) -> None:
    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            result = import_spreadsheet(session, source_type, file_path, sheet_name=sheet_name)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(
        f"[green]Imported batch {result.batch_id}:[/green] {result.records_created}/{result.rows_read} "
        f"records created, {result.errors} errors, {result.warnings} warnings."
    )
    if result.issues:
        table = Table(title=f"Import validation issues (batch {result.batch_id})")
        for column in ("Row", "Severity", "Code", "Field", "Message"):
            table.add_column(column, overflow="fold")
        for issue in result.issues[:50]:
            table.add_row(
                str(issue.row_number),
                issue.severity,
                issue.code,
                issue.field_name or "",
                issue.message,
            )
        console.print(table)
        if len(result.issues) > 50:
            console.print(f"... and {len(result.issues) - 50} more issues (run `report data-quality`).")


@import_app.command("sales")
def import_sales(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import sales CSV/XLSX data."""

    _import_file(ctx, "sales", file_path, sheet_name=sheet)


@import_app.command("expenses")
def import_expenses(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import expense CSV/XLSX data."""

    _import_file(ctx, "expenses", file_path, sheet_name=sheet)


@import_app.command("payroll")
def import_payroll(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import payroll CSV/XLSX data."""

    _import_file(ctx, "payroll", file_path, sheet_name=sheet)


@import_app.command("vat")
def import_vat(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import VAT CSV/XLSX data."""

    _import_file(ctx, "vat", file_path, sheet_name=sheet)


@import_app.command("inventory")
def import_inventory(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import inventory CSV/XLSX data."""

    _import_file(ctx, "inventory", file_path, sheet_name=sheet)


@import_app.command("refunds")
def import_refunds(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import refund CSV/XLSX data."""

    _import_file(ctx, "refunds", file_path, sheet_name=sheet)


@import_app.command("accounts")
def import_accounts(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import chart-of-accounts CSV/XLSX data."""

    _import_file(ctx, "accounts", file_path, sheet_name=sheet)


@import_app.command("products")
def import_products(
    ctx: typer.Context,
    file_path: Path,
    sheet: Annotated[str | None, typer.Option("--sheet", help="Optional worksheet name for XLSX files.")] = None,
) -> None:
    """Import product reference CSV/XLSX data."""

    _import_file(ctx, "products", file_path, sheet_name=sheet)


@app.command()
def validate(ctx: typer.Context) -> None:
    """Run non-destructive validation against imported and demo records."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            result = validate_records(session)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(
        f"Checked {result['records_checked']} records: "
        f"[red]{result['errors']} errors[/red], [yellow]{result['warnings']} warnings[/yellow]."
    )


def _parse_iso_date(value: str | None, option_name: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"{option_name} must use YYYY-MM-DD format.") from exc


@records_app.command("search")
def records_search(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Optional search text across raw and normalized fields.")] = "",
    entity: Annotated[str | None, typer.Option(help="Optional record type filter.")] = None,
    status: Annotated[str | None, typer.Option(help="Optional status filter.")] = None,
    account: Annotated[str | None, typer.Option(help="Optional account code filter.")] = None,
    date_from: Annotated[str | None, typer.Option("--from", help="Start date (YYYY-MM-DD).")] = None,
    date_to: Annotated[str | None, typer.Option("--to", help="End date (YYYY-MM-DD).")] = None,
    limit: Annotated[int, typer.Option(min=1, max=200)] = 20,
) -> None:
    """Search and filter raw and normalized record fields."""

    settings = _context(ctx).settings
    try:
        parsed_from = _parse_iso_date(date_from, "--from")
        parsed_to = _parse_iso_date(date_to, "--to")
        migrate_database(settings)
        with session_scope(settings) as session:
            results = search_records(
                session,
                query,
                entity_type=entity,
                status=status,
                account_code=account,
                date_from=parsed_from,
                date_to=parsed_to,
                limit=limit,
            )
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    title = f"Search: {query}" if query.strip() else "Filtered records"
    table = Table(title=title)
    for column in ("ID", "Type", "Date", "Description", "Counterparty", "Amount", "External ID", "Status"):
        table.add_column(column, overflow="fold")
    for result in results:
        table.add_row(
            str(result.id),
            result.record_type,
            result.occurred_on,
            result.description,
            result.counterparty,
            result.amount,
            result.external_id,
            result.status,
        )
    console.print(table)


@records_app.command("show")
def records_show(ctx: typer.Context, record_id: int) -> None:
    """Display full details, raw vs normalized values, and provenance for one record."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            detail = get_record_detail(session, record_id)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    if detail is None:
        _error(f"Record {record_id} does not exist.")

    info = Table(title=f"Record {detail.id} ({detail.record_type})")
    info.add_column("Field")
    info.add_column("Value", overflow="fold")
    rows = [
        ("External ID", detail.external_id or ""),
        ("Occurred on", detail.occurred_on),
        ("Amount", f"{detail.amount} {detail.currency}"),
        ("Status", detail.status),
        ("Duplicate of", str(detail.duplicate_of_id) if detail.duplicate_of_id else ""),
        ("Related group", detail.related_group_key or ""),
        ("Account code", detail.account_code or ""),
        ("Tax code", detail.tax_code or ""),
        ("Reference", detail.reference or ""),
        ("Description (raw)", detail.description_raw or ""),
        ("Description (normalized)", detail.description_normalized or "(not normalized)"),
        ("Counterparty (raw)", detail.counterparty_raw or ""),
        ("Counterparty (normalized)", detail.counterparty_normalized or "(not normalized)"),
    ]
    for field_name, value in rows:
        info.add_row(field_name, value)
    console.print(info)

    if detail.import_source:
        src = detail.import_source
        console.print(
            f"[bold]Import source:[/bold] batch {src['batch_id']} "
            f"({src['source_name']}, row {src['row_number']}, status={src['validation_status']})"
        )
    if detail.journal_lines:
        jtable = Table(title="Journal lines")
        for col in ("Entry", "Status", "Account", "Debit", "Credit"):
            jtable.add_column(col)
        for line in detail.journal_lines:
            jtable.add_row(
                str(line["entry_id"]),
                line["status"],
                line["account_code"],
                line["debit"],
                line["credit"],
            )
        console.print(jtable)
    if detail.validation_issues:
        itable = Table(title="Validation issues")
        for col in ("ID", "Severity", "Code", "Field", "Message"):
            itable.add_column(col, overflow="fold")
        for issue in detail.validation_issues:
            itable.add_row(
                str(issue["id"]),
                issue["severity"],
                issue["code"],
                issue["field"],
                issue["message"],
            )
        console.print(itable)
    if detail.proposals:
        ptable = Table(title="Linked cleanup proposals")
        for col in ("Proposal ID", "Type", "Role", "Confidence", "Status"):
            ptable.add_column(col)
        for prop in detail.proposals:
            ptable.add_row(
                str(prop["proposal_id"]),
                prop["proposal_type"],
                prop["role"],
                f"{prop['confidence']}%",
                prop["status"],
            )
        console.print(ptable)


@optimize_app.command("scan")
def optimize_scan(
    ctx: typer.Context,
    entity: Annotated[str | None, typer.Option(help="Optional record type filter.")] = None,
) -> None:
    """Apply safe formatting normalization and create review-required proposals."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            result = scan(session, entity_type=entity)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(
        "[green]Scan complete:[/green] "
        f"{result['records_scanned']} records, {result['automatic_normalizations']} safe normalizations, "
        f"{result['exact_duplicate_proposals']} exact duplicates, "
        f"{result['possible_duplicate_proposals']} near duplicates, "
        f"{result['alias_group_proposals']} alias groups, "
        f"{result['canonical_description_proposals']} description labels, "
        f"{result['related_record_group_proposals']} related-record groups."
    )


def _render_proposals(ctx: typer.Context, status: str | None) -> None:
    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            proposals = list_proposals(session, status=status)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    table = Table(title="Cleanup proposals")
    for column in ("ID", "Type", "Rule", "Confidence", "Status"):
        table.add_column(column)
    for proposal in proposals:
        table.add_row(
            str(proposal.id),
            proposal.proposal_type,
            proposal.rule_name,
            f"{proposal.confidence}%",
            proposal.status,
        )
    console.print(table)


@optimize_app.command("list")
def optimize_list(
    ctx: typer.Context,
    status: Annotated[str | None, typer.Option(help="Proposal status to show; omit for all.")] = "pending",
) -> None:
    """List cleanup proposals without applying them."""

    _render_proposals(ctx, status=status)


@optimize_app.command("proposals")
def optimize_proposals(
    ctx: typer.Context,
    status: Annotated[str | None, typer.Option(help="Proposal status to show; omit for all.")] = "pending",
) -> None:
    """Alias for `optimize list` to view cleanup proposals."""

    _render_proposals(ctx, status=status)


@optimize_app.command("show")
def optimize_show(ctx: typer.Context, proposal_id: int) -> None:
    """Show records, evidence, and intended effect for one proposal."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            proposal = get_proposal(session, proposal_id)
            if proposal is None:
                _error(f"Proposal {proposal_id} does not exist.")
            record_rows = [
                [
                    link.role,
                    str(link.record.id),
                    link.record.external_id or "",
                    link.record.description_raw or "",
                    str(link.record.amount_cents),
                ]
                for link in proposal.records
            ]
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(f"[bold]Proposal {proposal.id}: {proposal.proposal_type}[/bold]")
    console.print(f"Status: {proposal.status}; confidence: {proposal.confidence}%; rule: {proposal.rule_name}")
    console.print(f"Evidence: {proposal.evidence}")
    console.print(f"Proposed change: {proposal.proposed_change}")
    table = Table(title="Affected records")
    for column in ("Role", "ID", "External ID", "Description", "Amount cents"):
        table.add_column(column, overflow="fold")
    for row in record_rows:
        table.add_row(*row)
    console.print(table)


@optimize_app.command("apply")
def optimize_apply(
    ctx: typer.Context,
    proposal_id: int,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm the review-required change.")] = False,
) -> None:
    """Apply a reviewed cleanup proposal; raw source data and amounts stay untouched."""

    if not yes:
        _error("Applying a proposal requires explicit confirmation with --yes.")
    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            proposal = apply_proposal(session, proposal_id)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(f"[green]Applied proposal {proposal.id}.[/green] Original source data remains retained.")


@optimize_app.command("rollback")
def optimize_rollback(
    ctx: typer.Context,
    proposal_id: int,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm rolling back the applied proposal.")] = False,
    reason: Annotated[str | None, typer.Option(help="Optional rollback reason.")] = None,
) -> None:
    """Roll back an applied cleanup proposal using its recorded audit snapshot."""

    if not yes:
        _error("Rolling back a proposal requires explicit confirmation with --yes.")
    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            proposal = rollback_proposal(session, proposal_id, reason=reason)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(f"[yellow]Rolled back proposal {proposal.id}.[/yellow] Pre-apply values restored.")


@optimize_app.command("reject")
def optimize_reject(
    ctx: typer.Context,
    proposal_id: int,
    reason: Annotated[str | None, typer.Option(help="Optional review reason.")] = None,
) -> None:
    """Reject a proposal without changing any records."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            proposal = reject_proposal(session, proposal_id, reason=reason)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(f"[yellow]Rejected proposal {proposal.id}.[/yellow]")


@report_app.command("data-quality")
def report_data_quality(ctx: typer.Context) -> None:
    """Summarize unresolved issues and cleanup work."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            summary = data_quality_summary(session)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    table = Table(title="Data-quality summary")
    table.add_column("Metric")
    table.add_column("Value")
    for key in ("records", "active_records", "unresolved_errors", "unresolved_warnings", "pending_proposals"):
        table.add_row(key.replace("_", " ").title(), str(summary[key]))
    console.print(table)
    issues_by_code = summary["issues_by_code"]
    if issues_by_code:
        console.print("Issues by code:")
        for code, count in issues_by_code.items():
            console.print(f"- {code}: {count}")


@report_app.command("audit-log")
def report_audit_log(
    ctx: typer.Context,
    proposal: Annotated[int | None, typer.Option(help="Optional proposal ID filter.")] = None,
) -> None:
    """Show automatic normalizations and review decisions."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            events = audit_events(session, proposal_id=proposal)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    table = Table(title="Audit log")
    for column in ("ID", "Timestamp", "Event", "Entity", "Proposal", "Details"):
        table.add_column(column, overflow="fold")
    for event in events:
        table.add_row(
            str(event.id),
            event.created_at.isoformat() if event.created_at else "",
            event.event_type,
            f"{event.entity_type}:{event.entity_id or ''}",
            str(event.proposal_id or ""),
            str(event.details),
        )
    console.print(table)


@export_app.command("cleaned-data")
def export_cleaned(
    ctx: typer.Context,
    output_path: Path,
    force: Annotated[bool, typer.Option("--force", help="Replace an existing output file.")] = False,
) -> None:
    """Export active cleaned records, unresolved issues, and audit history to XLSX."""

    settings = _context(ctx).settings
    try:
        migrate_database(settings)
        with session_scope(settings) as session:
            path = export_cleaned_data(session, output_path, force=force)
    except Exception as exc:  # noqa: BLE001
        _error(str(exc))
    console.print(f"[green]Exported workbook:[/green] {path}")
