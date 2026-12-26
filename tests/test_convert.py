# tests/test_convert.py — JSON/Markdown/manifest output.
# Author: David Malko

"""Tests that conversion writes faithful files, an integrity manifest, and that
the ``complete`` flag honestly reflects the verification result."""

import hashlib
import json
from pathlib import Path

import pytest

from gemini_export.convert import conversation_to_markdown, convert, find_strays
from gemini_export.models import ROLE_MODEL, ROLE_USER, Conversation, Turn


def _sample():
    return [
        Conversation(
            "id1",
            "Capital of France",
            [Turn(ROLE_USER, "What is the capital?"), Turn(ROLE_MODEL, "Paris.")],
            source="scraper",
        ),
        # Non-Latin title must still produce an ASCII filename.
        Conversation(
            "id2",
            "Привіт світ",
            [Turn(ROLE_USER, "Привіт"), Turn(ROLE_MODEL, "Вітаю")],
            source="scraper",
        ),
    ]


def test_convert_writes_files_and_manifest(tmp_path):
    manifest = convert(_sample(), tmp_path, complete=True)
    assert manifest["conversation_count"] == 2
    assert manifest["complete"] is True
    files = {p.name for p in tmp_path.iterdir()}
    assert "manifest.json" in files
    # Each conversation yields a .json and .md, filenames are ASCII.
    md_files = [p for p in tmp_path.iterdir() if p.suffix == ".md"]
    json_files = [
        p for p in tmp_path.iterdir() if p.suffix == ".json" and p.name != "manifest.json"
    ]
    assert len(md_files) == 2
    assert len(json_files) == 2
    for p in tmp_path.iterdir():
        assert p.name.isascii(), f"non-ascii filename: {p.name}"


def test_manifest_has_checksums(tmp_path):
    convert(_sample(), tmp_path, complete=True)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["conversations"]:
        assert len(entry["body_sha256"]) == 64
        assert len(entry["json_sha256"]) == 64
        assert len(entry["md_sha256"]) == 64


def test_complete_flag_reflects_verification(tmp_path):
    manifest = convert(_sample(), tmp_path, complete=False)
    assert manifest["complete"] is False


def test_dry_run_writes_nothing(tmp_path):
    manifest = convert(_sample(), tmp_path, complete=True, dry_run=True)
    assert manifest["conversation_count"] == 2
    assert list(tmp_path.iterdir()) == []  # nothing on disk


def test_markdown_structure_and_image_placeholder():
    conv = Conversation(
        "id3",
        "Image",
        [Turn(ROLE_USER, "draw a cat"), Turn(ROLE_MODEL, "")],
    )
    md = conversation_to_markdown(conv)
    assert md.startswith("# Image")
    assert "## David" in md
    assert "## Gemini" in md
    assert "image or no text response" in md


def test_manifest_checksums_match_the_files_on_disk(tmp_path):
    # Text mode would write CRLF on Windows, and then no checksum matches its file.
    manifest = convert(_sample(), tmp_path, complete=True)
    for entry in manifest["conversations"]:
        for kind in ("json", "md"):
            data = (tmp_path / entry[f"{kind}_file"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == entry[f"{kind}_sha256"]
            assert b"\r\n" not in data
    assert b"\r\n" not in (tmp_path / "manifest.json").read_bytes()


@pytest.mark.parametrize("cid", ["../../../escaped", "a/b", "c:1", "what?", "..", "", "x" * 300])
def test_unusual_ids_stay_inside_the_output_folder(tmp_path, cid):
    # A title without Latin letters makes the id the file name.
    out = tmp_path / "a" / "b" / "c" / "out"
    title = "".join(map(chr, (0x41F, 0x440, 0x438, 0x432, 0x456, 0x442)))
    conv = Conversation(cid, title, [Turn(ROLE_USER, "q"), Turn(ROLE_MODEL, "a")])
    entry = convert([conv], out)["conversations"][0]
    expected = {out / entry["json_file"], out / entry["md_file"], out / "manifest.json"}
    assert {p for p in tmp_path.rglob("*") if p.is_file()} == expected
    assert all(p.stat().st_size > 0 for p in expected)


def test_ordinary_ids_keep_their_file_name(tmp_path):
    conv = Conversation("c_1a2B-3", "???", [Turn(ROLE_USER, "q")])
    entry = convert([conv], tmp_path)["conversations"][0]
    assert entry["json_file"] == "0001_c_1a2B-3.json"


def test_half_an_emoji_does_not_stop_the_conversion(tmp_path):
    # A title cut in the middle of an emoji arrives as a lone surrogate, which UTF-8 rejects.
    half = json.loads('"\\ud83d"')
    conv = Conversation("id1", "Cut " + half, [Turn(ROLE_USER, "q" + half), Turn(ROLE_MODEL, "a")])
    entry = convert([conv], tmp_path)["conversations"][0]
    data = (tmp_path / entry["json_file"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["json_sha256"]
    assert json.loads(data.decode("utf-8"))["turns"][1]["text"] == "a"


def test_a_broken_off_conversion_leaves_no_manifest_of_the_earlier_one(tmp_path, monkeypatch):
    convert(_sample(), tmp_path, complete=True)
    real, files = Path.write_bytes, []

    def disk_full(self, data):
        files.append(self.name)
        if len(files) == 3:
            raise OSError(28, "No space left on device")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", disk_full)
    with pytest.raises(OSError):
        convert(_sample(), tmp_path, complete=False)
    # The old one says complete=true, beside files that are partly new.
    assert not (tmp_path / "manifest.json").exists()


def test_find_strays_lists_only_files_of_an_earlier_export(tmp_path):
    first = [Conversation(f"f{i}", f"First {i}", [Turn(ROLE_USER, f"q{i}")]) for i in range(1, 3)]
    convert(first, tmp_path)
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    (tmp_path / "verify_report.json").write_text("{}", encoding="utf-8")
    manifest = convert([Conversation("s1", "Second", [Turn(ROLE_USER, "q")])], tmp_path)
    assert find_strays(tmp_path, manifest) == [
        "0001_first-1.json", "0001_first-1.md", "0002_first-2.json", "0002_first-2.md",
    ]
    assert find_strays(tmp_path / "missing", manifest) == []
