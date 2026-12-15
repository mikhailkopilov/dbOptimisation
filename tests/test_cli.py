from __future__ import annotations

from typer.testing import CliRunner

from accounting_db.cli import app

runner = CliRunner(env={"COLUMNS": "140"})


def test_cli_can_initialize_database(tmp_path):
    database = tmp_path / "cli.db"
    result = runner.invoke(app, ["--db", str(database), "init"])
    assert result.exit_code == 0, result.output
    assert database.exists()


def test_cli_help_lists_primary_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "optimize" in result.output
    assert "import" in result.output
    assert "records" in result.output


def test_cli_search_filters_and_record_show(tmp_path):
    database = tmp_path / "cli.db"
    assert runner.invoke(app, ["--db", str(database), "seed", "--months", "3"]).exit_code == 0

    search_text = runner.invoke(app, ["--db", str(database), "records", "search", "marketplace fee"])
    assert search_text.exit_code == 0, search_text.output
    assert "Marketplace" in search_text.output

    search_filtered = runner.invoke(
        app,
        [
            "--db",
            str(database),
            "records",
            "search",
            "--entity",
            "expenses",
            "--account",
            "PAYMENT_FEES",
            "--from",
            "2026-12-01",
            "--to",
            "2026-12-31",
        ],
    )
    assert search_filtered.exit_code == 0, search_filtered.output
    assert "FEE-DEMO-9001" in search_filtered.output

    show_ok = runner.invoke(app, ["--db", str(database), "records", "show", "1"])
    assert show_ok.exit_code == 0, show_ok.output
    assert "Description (raw)" in show_ok.output
    assert "Journal lines" in show_ok.output

    show_missing = runner.invoke(app, ["--db", str(database), "records", "show", "999999"])
    assert show_missing.exit_code == 1
    assert "does not exist" in show_missing.output


def test_cli_optimize_proposals_alias_and_import_validation_output(tmp_path):
    database = tmp_path / "cli.db"
    assert runner.invoke(app, ["--db", str(database), "seed", "--months", "3"]).exit_code == 0
    assert runner.invoke(app, ["--db", str(database), "optimize", "scan"]).exit_code == 0

    proposals_out = runner.invoke(app, ["--db", str(database), "optimize", "proposals"])
    assert proposals_out.exit_code == 0, proposals_out.output
    assert "exact_duplicate" in proposals_out.output

    # Applying without --yes must fail cleanly.
    apply_no_yes = runner.invoke(app, ["--db", str(database), "optimize", "apply", "1"])
    assert apply_no_yes.exit_code == 1
    assert "--yes" in apply_no_yes.output

    apply_yes = runner.invoke(app, ["--db", str(database), "optimize", "apply", "1", "--yes"])
    assert apply_yes.exit_code == 0, apply_yes.output

    # Row-level import validation issues should print cleanly.
    bad_csv = tmp_path / "bad_expenses.csv"
    bad_csv.write_text(
        "external_id,date,description,counterparty,amount,currency,tax_code,account_code,reference\n"
        "BAD-1,not-a-date,Broken row,Nordhandel GmbH,-10.00,EUR,DEMO_INPUT_VAT,OPERATING_EXPENSES,REF-B1\n",
        encoding="utf-8",
    )
    imp = runner.invoke(app, ["--db", str(database), "import", "expenses", str(bad_csv)])
    assert imp.exit_code == 0, imp.output
    assert "invalid_date" in imp.output

    dq = runner.invoke(app, ["--db", str(database), "report", "data-quality"])
    assert dq.exit_code == 0, dq.output
    assert "invalid_date" in dq.output

    out_xlsx = tmp_path / "cleaned.xlsx"
    exp = runner.invoke(app, ["--db", str(database), "export", "cleaned-data", str(out_xlsx)])
    assert exp.exit_code == 0, exp.output
    assert out_xlsx.exists()
