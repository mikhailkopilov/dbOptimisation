# Online Shop Accounting Database

## Purpose

Build a terminal-based Python application that represents the accounting data of a German online shop. The application will use a local mock database and structured spreadsheet imports and exports.

The first release focuses on making accounting data easier to search, filter, and review. It will detect duplicate, inconsistent, incomplete, and closely related records, then propose safe cleanup actions. It will not make financial or business decisions for the user.

## Intended MVP outcome

A user can create a local demo database, import accounting spreadsheets, inspect the imported records in the terminal, run a data-quality review, approve or reject cleanup proposals, and export a cleaned workbook plus an audit report.

## Business context

- Business type: German online shop
- Geography and currency: Germany, EUR
- Database for MVP: SQLite stored locally
- Interface for MVP: terminal commands only
- Source data: locally generated mock data and user-provided CSV/XLSX files
- Accounting convention: double-entry-capable data model, designed around German VAT and payroll concepts

## Core data model

### General accounting

- Chart of accounts
- Financial accounts: bank, cash, payment processor clearing, credit card, accounts receivable, accounts payable, revenue, expense, tax, and payroll accounts
- Journal entries and journal-entry lines
- Transactions and transaction allocations
- Fiscal periods and accounting status

### Online-shop operations

- Products and SKUs
- Sales orders and order lines
- Customers
- Payments, refunds, discounts, shipping income, and payment-processing fees
- Inventory movements and supplier purchases
- Vendors, purchase orders, bills, and operating expenses

### German taxes

- VAT rates and VAT codes, including standard and reduced rates
- Taxable sales, input VAT, output VAT, VAT adjustments, and VAT payments
- VAT reporting periods and report summaries
- Tax-related account mappings

### Payroll

- Employees and employment details required for the mock model
- Payroll periods and pay runs
- Gross pay, deductions, employer contributions, net pay, and payment status
- Payroll tax and social-insurance contribution records
- Payroll journal-entry mappings

### Data quality and auditability

- Imported-file records and row-level import results
- Original source values retained separately from normalized values
- Validation errors and warnings
- Cleanup proposals, approval/rejection decisions, and the final applied change
- User/action timestamps for the local audit trail

## Spreadsheet workflow

The app will use documented CSV/XLSX templates with stable column names and identifiers. Initial templates are:

1. Chart of accounts
2. Sales, payments, and refunds
3. Expenses and supplier bills
4. Products and inventory movements
5. Payroll
6. VAT rates, VAT transactions, and VAT payments

Import processing will validate dates, decimal values, VAT codes, account references, required fields, duplicate external IDs, and allowable statuses. It will preserve the source workbook unchanged. Exports will include cleaned data, unresolved issues, and an audit log of applied proposals.

## MVP data optimizer

### Automatic safe normalization

The application may apply the following reversible, logged transformations automatically:

- Trim leading and trailing whitespace
- Collapse repeated internal whitespace
- Normalize text casing when it does not change the identifier meaning
- Normalize dates, decimal separators, currency values, and phone/email formatting where parsing is unambiguous
- Standardize known empty-value markers such as `N/A`, `-`, and blank cells

### Review-required proposals

The application must request user approval before it:

- Merges transaction, vendor, customer, product, employee, or account records
- Reassigns a category, account, VAT code, payroll field, or transaction type
- Combines similar descriptions into a shared canonical label
- Discards a duplicate row or supersedes one source record with another
- Changes accounting amounts, tax amounts, tax periods, payroll amounts, or journal entries

### Initial detection rules

- Exact duplicate detection using stable external identifiers and full row fingerprints
- Near-duplicate detection using matched dates, amounts, counterparties, references, and description similarity
- Vendor, customer, and product alias grouping
- Text normalization suggestions for inconsistent descriptions and labels
- Missing-field, invalid-code, and conflicting-reference checks
- Related-record grouping, for example a sale, payment-provider fee, refund, and bank settlement belonging to the same order or payout

Each proposal must show the evidence, confidence/rule used, source record IDs, planned effect, and a reversible audit entry after approval.

## Command-line interface

The exact command names may evolve, but the MVP should support these workflows:

```bash
accounting init
accounting seed --months 12
accounting import sales path/to/sales.xlsx
accounting import payroll path/to/payroll.csv
accounting validate
accounting records search "marketplace fee"
accounting optimize scan
accounting optimize proposals
accounting optimize apply PROPOSAL_ID
accounting optimize reject PROPOSAL_ID
accounting export cleaned-data path/to/output.xlsx
accounting report data-quality
accounting report audit-log
```

## Technology plan

- Python 3.10+
- SQLite for the local MVP database
- SQLAlchemy for persistence and query models
- Alembic for database migrations
- Pydantic for input and configuration validation
- Typer for the command-line interface
- Rich for terminal tables, status messages, and reports
- Faker for deterministic mock-data generation
- Spreadsheet handling library selected during setup for CSV/XLSX import and export
- pytest for automated tests
- Optional future extensions: PostgreSQL and FastAPI, without making them MVP requirements

## Work plan

### Phase 1: foundation and development environment

1. Create a Python project layout and isolated local environment.
2. Add and lock the required dependencies.
3. Add configuration for database paths, locale, EUR currency, and demo-data seed values.
4. Configure test execution, formatting, and basic command help.
5. Create the initial SQLite database and Alembic migration workflow.

### Phase 2: accounting model and mock data

1. Define the chart of accounts and double-entry journal structures.
2. Implement core accounting, shop, VAT, payroll, import, and audit models.
3. Define spreadsheet schemas and validation rules.
4. Generate deterministic sample data for at least 12 months of shop activity.
5. Include intentional data-quality issues in mock files: aliases, duplicates, malformed values, missing fields, and inconsistent descriptions.

### Phase 3: imports, search, and reporting

1. Implement CSV/XLSX import commands and row-level validation output.
2. Preserve raw input values and link records to their import source.
3. Implement record search, filtering, and terminal detail views.
4. Implement data-quality and audit-log reports.
5. Export cleaned data and unresolved exceptions to spreadsheets.

### Phase 4: optimization workflow

1. Implement safe automatic normalizations with complete audit logging.
2. Implement exact-duplicate and near-duplicate rules.
3. Implement alias grouping and canonical-name suggestions.
4. Implement related-record grouping for common online-shop flows.
5. Implement proposal review, approval, rejection, and rollback-safe application.

### Phase 5: quality and launch readiness

1. Test imports, tax and payroll data validation, optimization rules, and exports.
2. Test that original source values remain recoverable after cleanup.
3. Add sample commands, spreadsheet templates, and setup documentation.
4. Verify a new user can initialize, seed, scan, review, apply, and export using only documented commands.

## MVP acceptance criteria

- A clean checkout can create and use a local SQLite database.
- The seeded data represents a German online shop with sales, refunds, expenses, inventory, VAT, and payroll records.
- CSV/XLSX imports report invalid rows without silently losing source information.
- Search can find records by original and normalized descriptions, counterparties, IDs, and related fields.
- The optimizer finds seeded duplicates and inconsistencies, explains each proposal, and does not apply review-required changes without approval.
- Every applied change can be traced to its source record and approval decision.
- The app exports a spreadsheet containing cleaned records and a separate list of unresolved data-quality issues.
- Automated tests cover the principal import, detection, approval, and audit paths.

## Project limitations

### Legal and accounting limitations

- This project is an educational and portfolio application. It is not tax, payroll, accounting, or legal advice.
- It is not a certified German accounting system and must not be used to file VAT returns, payroll reports, financial statements, or other official submissions.
- The German VAT and payroll model is a simplified representation. It will not attempt to keep pace with all legal rates, exemptions, filing rules, reporting deadlines, or social-insurance requirements.
- It does not replace professional bookkeeping, a tax adviser, payroll provider, or audit process.
- The application must label mock data clearly and must not present generated figures as compliance-ready records.

### MVP product limitations

- The MVP is local and single-user only. It has no login, user roles, cloud synchronization, multi-company management, or concurrent editing.
- The MVP does not connect to banks, payment providers, marketplaces, payroll services, tax portals, or e-commerce platforms.
- It will use mock data and manually imported spreadsheets only.
- It does not execute payments, submit tax filings, calculate authoritative payroll, or reconcile a live bank account.
- It does not provide financial forecasting, spending recommendations, fraud detection, or autonomous bookkeeping.
- The first release handles supported template formats only. Unstructured workbooks, scanned PDFs, and arbitrary third-party exports may require manual preparation.
- Duplicate and similarity detection is heuristic. It produces reviewable proposals, not guaranteed truth.
- Automatic cleanup is limited to unambiguous formatting normalization. Every merge, semantic classification, deletion, or accounting-value change requires user approval.
- Rollback will preserve auditability but may not restore a source spreadsheet itself; the untouched original import remains the source of record.

### Security and data limitations

- Local storage is not encrypted by the application in the MVP.
- The user is responsible for controlling access to the project folder, database, and exported files.
- Real personal, employee, customer, and payment data should not be placed in the mock-data environment.
- Backup, disaster recovery, and data-retention policies are outside MVP scope.

## Deferred work

- PostgreSQL deployment and multi-user access
- Web API and graphical interface
- Bank and marketplace integrations
- Full German tax and payroll compliance workflows
- OCR or PDF invoice processing
- Advanced reconciliation, forecasting, anomaly detection, and business recommendations
- Localization beyond the German online-shop demo
