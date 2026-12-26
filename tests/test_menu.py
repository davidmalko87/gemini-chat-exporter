# tests/test_menu.py — the interactive menu runs the same code as the CLI.
# Author: David Malko

"""Drives the menu through input() and checks it shows and writes what the CLI does."""

import json

import pytest

from gemini_export.menu import run_menu


@pytest.fixture
def answer(monkeypatch):
    """Feed the menu a list of answers; it then exits by itself (choice 0)."""

    def _answer(*lines: str) -> int:
        pending = iter([*lines, "0"])
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(pending))
        return run_menu()

    return _answer


def _duplicated_takeout(path):
    entries = [{"role": "user", "text": "same"}, {"role": "model", "text": "same reply"}]
    data = {"conversations": [{"id": f"c{i}", "entries": entries} for i in range(3)]}
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_verify_shows_the_result_and_writes_the_report(answer, fixtures_dir, tmp_path, capsys):
    assert answer("1", str(fixtures_dir / "corrupted_sample.txt")) == 0
    assert "RESULT: FAIL" in capsys.readouterr().out
    assert (tmp_path / "verify_report.json").exists()


def test_import_takeout_shows_the_verification(answer, tmp_path, capsys):
    takeout = _duplicated_takeout(tmp_path / "takeout.json")
    answer("2", takeout, "")
    printed = capsys.readouterr().out
    assert "RESULT: FAIL" in printed
    assert "FAILED verification" in printed
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["complete"] is False
    assert manifest["verification"]["failures"]


def test_import_takeout_uses_min_run(answer, tmp_path, capsys, monkeypatch):
    # A permissive ratio leaves only the run check, which has to follow MIN_RUN here too.
    monkeypatch.setenv("DUP_RATIO_FAIL", "1")
    monkeypatch.setenv("MIN_RUN", "3")
    answer("2", _duplicated_takeout(tmp_path / "takeout.json"), "")
    assert "RESULT: FAIL" in capsys.readouterr().out


def test_convert_asks_for_the_output_folder(answer, fixtures_dir, tmp_path):
    answer("3", str(fixtures_dir / "clean_sample.txt"), "chosen")
    manifest = json.loads((tmp_path / "chosen" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["complete"] is True


def test_reconcile_writes_the_recoverable_ids(answer, fixtures_dir, tmp_path):
    scraper = str(fixtures_dir / "corrupted_sample.txt")
    answer("4", scraper, str(fixtures_dir / "takeout_conversations.json"))
    report = json.loads((tmp_path / "reconcile_report.json").read_text(encoding="utf-8"))
    assert report["corrupt_in_scraper"] == 5


def test_an_unreadable_file_returns_to_the_menu(answer, fixtures_dir, tmp_path, capsys):
    broken = tmp_path / "broken.ndjson"
    broken.write_text('{"id": \n', encoding="utf-8")
    not_a_zip = tmp_path / "takeout.zip"
    not_a_zip.write_bytes(b"not a zip")
    clean = str(fixtures_dir / "clean_sample.txt")
    assert answer("1", str(broken), "2", str(not_a_zip), "", "1", clean) == 0
    printed = capsys.readouterr().out
    assert "broken.ndjson: Malformed NDJSON on line 1" in printed
    assert printed.count("[!]") >= 2
    assert "RESULT: PASS" in printed


def test_bad_env_file_is_reported(tmp_path, capsys):
    (tmp_path / ".env").write_text("MIN_RUN=ten\n", encoding="utf-8")
    assert run_menu() == 2
    assert "MIN_RUN" in capsys.readouterr().out
