from pathlib import Path

import pytest
from typer.testing import CliRunner

from oc_car_leads.cli import app

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("NOTIFY_TO", "")
    return tmp_path


def test_sources_command(env: Path) -> None:
    result = runner.invoke(app, ["sources"])
    assert result.exit_code == 0 and "cargurus" in result.output and "cars_com" in result.output


def test_export_on_empty_db(env: Path) -> None:
    result = runner.invoke(app, ["export", "--csv", str(env / "out.csv")])
    assert result.exit_code == 0, result.output
    assert (env / "out.csv").read_text().startswith("id,lead_tier")


def test_notify_test_without_email_setup_explains(env: Path) -> None:
    result = runner.invoke(app, ["notify", "--test"])
    assert result.exit_code == 2
