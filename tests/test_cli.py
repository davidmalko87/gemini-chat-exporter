# tests/test_cli.py — end-to-end CLI exit codes and side effects.
# Author: David Malko

"""Tests the CLI returns the right exit codes and writes the right artifacts.

``--verify`` / ``--validate`` must exit non-zero on a corrupt export so they can
gate cron jobs and CI; conversion must honor ``--dry-run``."""

import json
from pathlib import Path

import pytest

from gemini_export.cli import main


def test_verify_corrupted_returns_1(fixtures_dir, tmp_path):
    rc = main(["--verify", str(fixtures_dir / "corrupted_sample.txt"), "--out", str(tmp_path)])
    assert rc == 1
    assert (tmp_path / "verify_report.json").exists()


def test_validate_clean_returns_0(fixtures_dir, tmp_path):
    rc = main(["--validate", str(fixtures_dir / "clean_sample.txt"), "--out", str(tmp_path)])
    assert rc == 0


def test_convert_dry_run_writes_nothing(fixtures_dir, tmp_path):
    rc = main(
        ["--convert", str(fixtures_dir / "clean_sample.txt"), "--out", str(tmp_path), "--dry-run"]
    )
    assert rc == 0
    assert list(tmp_path.iterdir()) == []


def test_import_takeout_writes_manifest(fixtures_dir, tmp_path):
    takeout = str(fixtures_dir / "takeout_conversations.json")
    rc = main(["--import-takeout", takeout, "--out", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "manifest.json").exists()


def test_reconcile_cli_writes_report(fixtures_dir, tmp_path):
    rc = main(
        [
            "--reconcile",
            str(fixtures_dir / "corrupted_sample.txt"),
            str(fixtures_dir / "takeout_conversations.json"),
            "--out",
            str(tmp_path),
        ]
    )
    assert rc == 0
    assert (tmp_path / "reconcile_report.json").exists()


def test_dup_ratio_override_makes_corrupted_pass(fixtures_dir, tmp_path):
    # With a permissive threshold the ratio check won't fire, but the contiguous
    # run still will -> still fails. Proves the run check is independent.
    rc = main(
        [
            "--verify",
            str(fixtures_dir / "corrupted_sample.txt"),
            "--dup-ratio",
            "0.99",
            "--out",
            str(tmp_path),
        ]
    )
    assert rc == 1  # contiguous run still trips it


def _write_ndjson(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return str(path)


def _record(i):
    turns = [{"role": "user", "text": f"question {i}"}, {"role": "model", "text": f"answer {i}"}]
    return {"id": f"good{i}", "title": f"Chat {i}", "turns": turns, "source": "scraper"}


def test_failed_chats_fail_verify_and_convert(tmp_path):
    lost = {"id": "f1", "title": "Lost", "turns": [], "source": "scraper",
            "flags": ["failed", "no-anchor"]}
    export = _write_ndjson(tmp_path / "chats.ndjson", [_record(1), lost])
    assert main(["--verify", export]) == 1
    out = tmp_path / "out"
    assert main(["--convert", export, "--out", str(out)]) == 1
    # Everything is still written, so the export can be inspected.
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["complete"] is False
    assert manifest["conversation_count"] == 2


def test_truncated_legacy_file_fails_verify(fixtures_dir, tmp_path):
    text = (fixtures_dir / "clean_sample.txt").read_text(encoding="utf-8")
    cut = tmp_path / "cut.txt"
    cut.write_text(text[: text.index("[id: bbbb000000000004]") + 8], encoding="utf-8")
    assert main(["--verify", str(cut)]) == 1


def test_convert_returns_1_when_verification_fails(fixtures_dir, tmp_path, capsys):
    out = tmp_path / "out"
    rc = main(["--convert", str(fixtures_dir / "corrupted_sample.txt"), "--out", str(out)])
    assert rc == 1
    assert "FAILED verification" in capsys.readouterr().out
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["complete"] is False
    assert (out / manifest["conversations"][0]["md_file"]).exists()


def test_import_takeout_returns_1_when_verification_fails(tmp_path, capsys):
    entries = [{"role": "user", "text": "same"}, {"role": "model", "text": "same reply"}]
    takeout = tmp_path / "takeout.json"
    takeout.write_text(
        json.dumps({"conversations": [{"id": f"c{i}", "entries": entries} for i in range(3)]}),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert main(["--import-takeout", str(takeout), "--out", str(out)]) == 1
    assert "FAILED verification" in capsys.readouterr().out
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["complete"] is False


def test_convert_of_an_empty_export_returns_1(tmp_path):
    empty = tmp_path / "empty.ndjson"
    empty.write_bytes(b"")
    out = tmp_path / "out"
    assert main(["--convert", str(empty), "--out", str(out)]) == 1
    assert (out / "manifest.json").exists()


@pytest.mark.parametrize(
    "argv",
    [
        # What a cron job runs when the variable behind the path is not set.
        ["--verify", ""],
        ["--validate", ""],
        ["--import-takeout", ""],
        ["--convert", ""],
        ["--reconcile", "export.txt", ""],
        ["--convert", "export.txt", "--out", ""],
        # Options without an action.
        ["--out", "somewhere"],
        ["--dry-run"],
        ["--dup-ratio", "0.05"],
        # Contradictory or impossible values.
        ["--convert", "export.txt", "--json-only", "--md-only"],
        ["--verify", "export.txt", "--dup-ratio", "5"],
        ["--verify", "export.txt", "--dup-ratio", "-1"],
        ["--verify", "export.txt", "--dup-ratio", "nan"],
    ],
)
def test_wrong_usage_exits_2(argv, fixtures_dir, tmp_path):
    (tmp_path / "export.txt").write_bytes((fixtures_dir / "clean_sample.txt").read_bytes())
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("action", ["--verify", "--convert"])
def test_takeout_file_with_the_wrong_action_is_an_error(fixtures_dir, tmp_path, capsys, action):
    # Its messages are not in "turns": every chat would be empty, in an export marked complete.
    assert main([action, str(fixtures_dir / "takeout_conversations.json")]) == 1
    assert "--import-takeout" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_no_arguments_prints_help_and_returns_0(capsys):
    assert main([]) == 0
    assert "usage:" in capsys.readouterr().out


def test_bad_env_file_is_a_usage_error(fixtures_dir, tmp_path, capsys):
    (tmp_path / ".env").write_text("DUP_RATIO_FAIL=0,05\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["--verify", str(fixtures_dir / "clean_sample.txt")])
    assert exc.value.code == 2
    assert "DUP_RATIO_FAIL" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["missing.ndjson", "broken.json", "list.json", "utf16.ndjson"])
def test_unreadable_input_is_one_line_and_returns_1(name, tmp_path, capsys):
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    (tmp_path / "utf16.ndjson").write_text("{}", encoding="utf-16")  # ">" in PowerShell 5.1
    assert main(["--verify", name]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("[!] ") and name in captured.err
    assert captured.err.count("\n") == 1
    assert "RESULT" not in captured.out
    assert not Path("verify_report.json").exists()


@pytest.mark.parametrize("sample, code", [("clean_sample.txt", 0), ("corrupted_sample.txt", 1)])
def test_dry_run_writes_no_verify_report(fixtures_dir, tmp_path, sample, code):
    rc = main(["--verify", str(fixtures_dir / sample), "--out", str(tmp_path), "--dry-run"])
    assert rc == code
    assert list(tmp_path.iterdir()) == []


def test_reconcile_names_the_file_it_cannot_read(fixtures_dir, tmp_path, capsys):
    (tmp_path / "gems.json").write_text('{"gems": []}', encoding="utf-8")
    assert main(["--reconcile", str(fixtures_dir / "clean_sample.txt"), "gems.json"]) == 1
    assert "gems.json" in capsys.readouterr().err


def test_dry_run_writes_no_reconcile_report(fixtures_dir, tmp_path):
    scraper = str(fixtures_dir / "corrupted_sample.txt")
    takeout = str(fixtures_dir / "takeout_conversations.json")
    assert main(["--reconcile", scraper, takeout, "--dry-run"]) == 0
    assert list(tmp_path.iterdir()) == []


def test_convert_warns_about_files_of_an_earlier_export(fixtures_dir, tmp_path, capsys):
    out = tmp_path / "out"
    assert main(["--convert", str(fixtures_dir / "clean_sample.txt"), "--out", str(out)]) == 0
    assert "not part of this export" not in capsys.readouterr().out
    before = {p.name for p in out.iterdir()}

    second = _write_ndjson(tmp_path / "second.ndjson", [_record(1)])
    assert main(["--convert", second, "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "8 file(s)" in printed and "not part of this export" in printed
    # A warning only: nothing is deleted.
    assert before <= {p.name for p in out.iterdir()}
