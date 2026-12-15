from __future__ import annotations

from typer.testing import CliRunner

from accounting_db.cli import app


def test_cli_can_initialize_database(tmp_path):
    runner = CliRunner()
    database = tmp_path / "cli.db"
    result = runner.invoke(app, ["--db", str(database), "init"])
    assert result.exit_code == 0, result.output
    assert database.exists()


def test_cli_help_lists_primary_commands():
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "optimize" in result.output
    assert "import" in result.output
