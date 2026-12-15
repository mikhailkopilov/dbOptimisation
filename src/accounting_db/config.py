"""Application settings and local path helpers."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field


class AppSettings(BaseModel):
    """Validated settings for the local MVP."""

    database_path: Path = Field(default_factory=lambda: Path("data/accounting.db"))
    currency: str = "EUR"
    locale: str = "de_DE"
    demo_seed: int = 20261213

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path.resolve()}"


def project_root() -> Path:
    """Return the repository root from the installed source layout."""

    return Path(__file__).resolve().parents[2]
