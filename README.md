# Online Shop Accounting Database

A local, terminal-based MVP for importing, validating, searching, and cleaning mock accounting data for a German online shop.

The system keeps original imported values intact, applies only safe reversible formatting normalization automatically with full audit logging, and requires explicit user approval before applying duplicates, alias unifications, canonical descriptions, or related-record groupings. It is an educational portfolio project and is not a certified accounting, tax, or payroll system.

## Requirements

- Python 3.10 or later
- A local virtual environment with the project dependencies installed

## Quick start

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/accounting init
.venv/bin/accounting seed --months 12
.venv/bin/accounting validate
.venv/bin/accounting optimize scan
.venv/bin/accounting optimize proposals
.venv/bin/accounting report data-quality
```

The default database is `data/accounting.db`. Pass `--db path/to/file.db` before any subcommand to target another local SQLite file.

## End-to-end sample workflow

Try importing the bundled dirty sample spreadsheets (which include whitespace/casing noise, duplicates, malformed dates, missing fields, payroll breakdown checks, and VAT period checks):

```bash
accounting init
accounting seed --months 12 --reset
accounting import expenses samples/sample_expenses_dirty.csv
accounting import payroll samples/sample_payroll_dirty.csv
accounting import vat samples/sample_vat_dirty.csv
accounting validate
accounting records search "marketplace fee"
accounting records search --entity expenses --account OPERATING_EXPENSES --from 2026-11-01
accounting records show 1
accounting optimize scan
accounting optimize proposals
accounting optimize show 1
accounting optimize apply 1 --yes
accounting optimize rollback 1 --yes --reason "Re-checking invoice"
accounting optimize reject 2 --reason "Confirmed distinct invoice"
accounting report data-quality
accounting report audit-log
accounting export cleaned-data outputs/cleaned-data.xlsx
```

## Common commands

| Command | Purpose |
| --- | --- |
| `accounting init` | Create the local SQLite database and apply Alembic migrations |
| `accounting seed --months 12 [--reset]` | Populate deterministic German online-shop mock data with cleanup cases |
| `accounting import <type> <file> [--sheet NAME]` | Import CSV/XLSX (`sales`, `refunds`, `expenses`, `inventory`, `payroll`, `vat`, `accounts`, `products`) |
| `accounting validate` | Run non-destructive validation checks across working records, journals, and pay runs |
| `accounting records search [QUERY] [--entity ...] [--account ...] [--status ...] [--from YYYY-MM-DD] [--to YYYY-MM-DD]` | Search and filter raw and normalized record fields |
| `accounting records show RECORD_ID` | Inspect raw vs normalized fields, import provenance, journal lines, issues, and proposals |
| `accounting optimize scan [--entity ...]` | Run safe logged normalizations and generate review-required cleanup proposals |
| `accounting optimize proposals` (or `list`) | List proposals by status (`--status pending\|applied\|rejected\|rolled_back`) |
| `accounting optimize show PROPOSAL_ID` | Inspect evidence, rule, confidence, affected records, and planned effect |
| `accounting optimize apply PROPOSAL_ID --yes` | Apply an approved proposal reversibly without mutating raw source data |
| `accounting optimize rollback PROPOSAL_ID --yes [--reason ...]` | Restore pre-apply values using the recorded audit snapshot |
| `accounting optimize reject PROPOSAL_ID [--reason ...]` | Reject a proposal without modifying records (and prevent re-proposing on re-scan) |
| `accounting report data-quality` | View record counts, unresolved issues by code, and pending proposals |
| `accounting report audit-log [--proposal ID]` | Inspect automatic normalizations, approvals, rejections, and rollbacks |
| `accounting export cleaned-data OUTPUT.xlsx [--force]` | Export `Cleaned data`, `Unresolved issues`, and `Audit log` sheets |

## Spreadsheet templates and samples

- Multi-sheet template workbook: [German_Online_Shop_Import_Templates.xlsx](templates/German_Online_Shop_Import_Templates.xlsx). When importing an XLSX template workbook, the importer automatically selects the matching sheet for the command (`Expenses`, `Payroll`, `VAT`, `Sales and refunds`, `Inventory`, `Chart of accounts`, `Products`), or you can pass `--sheet`.
- Sample dirty CSV files for testing: [samples/sample_expenses_dirty.csv](samples/sample_expenses_dirty.csv), [samples/sample_payroll_dirty.csv](samples/sample_payroll_dirty.csv), and [samples/sample_vat_dirty.csv](samples/sample_vat_dirty.csv).

### Supported columns

- **Transactions (`sales`, `refunds`, `expenses`, `inventory`)**: `external_id`, `date`, `description`, `counterparty`, `amount`, `currency`, `tax_code`, `account_code`, `reference`, optional `status`. Required: `external_id`, `date`, `description`, `amount`, `account_code`.
- **Payroll (`payroll`)**: transaction columns plus optional `employee_external_id`, `gross_pay`, `deductions`, `employer_contributions`, `net_pay` (validated for `gross_pay - deductions == net_pay` and persisted to `pay_runs`).
- **VAT (`vat`)**: transaction columns plus optional `taxable_amount`, `tax_amount`, `vat_period` (`YYYY-MM` or `YYYY-Q[1-4]`, persisted to `vat_records`).
- **Chart of accounts (`accounts`)**: required `account_code`, `account_name`, `account_type`, optional `active`.
- **Products (`products`)**: required `external_id`, `sku`, `product_name`, optional `active`.

Amounts use EUR and accept either `1200.50` or German decimal format `1200,50`. Dates accept `YYYY-MM-DD` or `DD.MM.YYYY`. Source rows are retained in `import_rows` even when validation fails.

## Running tests and checks

```bash
.venv/bin/pytest
.venv/bin/ruff check .
```

## MVP boundaries

- Local, single-user, SQLite only
- Mock data and manual CSV/XLSX imports only
- No live bank, marketplace, payroll, tax, or payment-provider integrations
- No official German VAT, payroll, or financial-statement filings or advice
- No automatic semantic merges, deletions, or changes to financial amounts

For the full scope and limitations, see [PROJECT_PLAN.md](PROJECT_PLAN.md).
