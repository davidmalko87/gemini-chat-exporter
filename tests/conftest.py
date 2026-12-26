# tests/conftest.py — shared pytest fixtures.
# Author: David Malko

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = ("OUTPUT_ROOT", "DUP_RATIO_FAIL", "MIN_RUN", "WRITE_JSON", "WRITE_MARKDOWN")


@pytest.fixture
def fixtures_dir() -> Path:
    """Directory holding the synthetic sample exports (no real personal data)."""
    return FIXTURES


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path) -> None:
    """Start every test in an empty folder, with no settings from the shell or a test before it.

    load_config() copies a .env file straight into os.environ, which monkeypatch does not
    see. Setting each variable first makes monkeypatch record the original state, so
    whatever load_config() leaves behind is undone after the test.
    """
    monkeypatch.chdir(tmp_path)
    for name in SETTINGS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
