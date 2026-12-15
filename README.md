# Online Shop Accounting Database

A local, terminal-based MVP for importing, validating, searching, and cleaning mock accounting data for a German online shop.

The system keeps original imported values, applies only safe formatting normalization automatically, and requires explicit approval before marking a possible duplicate as merged. It is an educational project and is not a compliant accounting, tax, or payroll system.

## Requirements

- Python 3.10 or later
- A virtual environment with the project dependencies installed

## Quick start

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/accounting init
.venv/bin/accounting seed --months 12
.venv/bin/accounting optimize scan
.venv/bin/accounting optimize list
.venv/bin/accounting report data-quality
```

The default database is `data/accounting.db`. Pass `--db path/to/file.db` before a command to use another local SQLite file.

## Common commands

```bash
accounting init
accounting seed --months 12 --reset
accounting import sales path/to/sales.xlsx
accounting import accounts path/to/chart-of-accounts.xlsx
accounting import products path/to/products.xlsx
accounting validate
accounting records search "marketplace fee"
accounting optimize scan
accounting optimize list
accounting optimize show PROPOSAL_ID
accounting optimize apply PROPOSAL_ID --yes
accounting optimize reject PROPOSAL_ID --reason "Not a duplicate"
accounting report data-quality
accounting report audit-log
accounting export cleaned-data outputs/cleaned-data.xlsx
```

## Spreadsheet templates

Use the ready-made [German online-shop import templates](templates/German_Online_Shop_Import_Templates.xlsx). The workbook contains an instruction sheet plus sheets for the chart of accounts, products, sales/refunds, expenses, inventory, payroll, and VAT.

## Supported spreadsheet columns

Imports accept CSV or XLSX with the following headers. `external_id`, `date`, `description`, `amount`, and `account_code` are required for a valid accounting record.

```text
external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference
```

Amounts use EUR and can be entered as `1200.50` or `1200,50`. The source row is retained even when validation fails.

The chart-of-accounts import requires `account_code`, `account_name`, and `account_type`. Product reference imports require `external_id`, `sku`, and `product_name`.

## MVP boundaries

- Local, single-user, SQLite only
- Mock data and manual CSV/XLSX imports only
- No live bank, marketplace, payroll, tax, or payment-provider integrations
- No official German VAT, payroll, or financial-statement calculations or filings
- No automatic semantic merges, reclassification, deletion, or change to financial amounts

For the full scope and limitations, see [PROJECT_PLAN.md](PROJECT_PLAN.md).
