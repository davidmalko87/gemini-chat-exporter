# tests/test_parsers.py — legacy txt / ndjson / json parsing.
# Author: David Malko

"""Offline tests for the on-disk parsers and format dispatch."""

import json

import pytest

from gemini_export.parsers import (
    load_conversations,
    parse_legacy_txt,
    parse_ndjson,
)

BOM = b"\xef\xbb\xbf"


def test_parse_legacy_corrupted(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "corrupted_sample.txt")
    assert len(convs) == 8
    assert convs[0].id == "aaaa000000000001"
    assert convs[0].title == "Capital of France"
    assert convs[0].turns[0].role == "user"
    assert convs[0].turns[1].role == "model"
    assert "Paris" in convs[0].turns[1].text


def test_parse_legacy_clean_with_image_only(fixtures_dir):
    convs = parse_legacy_txt(fixtures_dir / "clean_sample.txt")
    assert len(convs) == 4
    # Last conversation is an image-only response (empty model text).
    assert convs[3].is_body_empty()


def test_load_dispatch_ndjson(tmp_path):
    p = tmp_path / "x.ndjson"
    p.write_text(
        '{"id":"1","title":"t","turns":[{"role":"user","text":"q"}]}\n'
        "\n"  # blank line should be skipped
        '{"id":"2","title":"t2","turns":[]}\n',
        encoding="utf-8",
    )
    convs = load_conversations(p)
    assert [c.id for c in convs] == ["1", "2"]


def test_load_dispatch_json_array(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('[{"id":"1","title":"t","turns":[]}]', encoding="utf-8")
    assert len(load_conversations(p)) == 1


def test_load_dispatch_json_wrapped(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"conversations":[{"id":"1","title":"t","turns":[]}]}', encoding="utf-8")
    assert len(load_conversations(p)) == 1


def test_ndjson_keeps_raw_unicode_line_separators(tmp_path):
    # JSON.stringify writes these three unescaped; only LF separates NDJSON records.
    text = "one" + chr(0x2028) + "two" + chr(0x2029) + "three" + chr(0x85) + "four"
    record = {"id": "2", "title": "pasted", "turns": [{"role": "user", "text": text}]}
    lines = ['{"id":"1","title":"t","turns":[]}', json.dumps(record, ensure_ascii=False)]
    p = tmp_path / "x.ndjson"
    p.write_bytes("\r\n".join([*lines, ""]).encode("utf-8"))
    convs = parse_ndjson(p)
    assert [c.id for c in convs] == ["1", "2"]
    assert convs[1].turns[0].text == text


@pytest.mark.parametrize("name", ["x.ndjson", "x.json", "gemini_chats"])
def test_utf8_bom_is_ignored(tmp_path, name):
    # Windows PowerShell 5.1 puts a BOM in front of every file it writes as UTF-8.
    records = [{"id": str(i), "title": "t", "turns": []} for i in (1, 2)]
    if name.endswith(".json"):
        body = json.dumps(records)
    else:
        body = "\n".join(json.dumps(r) for r in records)
    p = tmp_path / name
    p.write_bytes(BOM + body.encode("utf-8"))
    assert [c.id for c in load_conversations(p)] == ["1", "2"]


@pytest.mark.parametrize(
    "line", ["[]", "7", '{"id":"1"}', '{"id":"1","turns":["text"]}', '{"id":"1","turns":3}']
)
def test_ndjson_names_the_line_that_is_not_a_conversation(tmp_path, line):
    p = tmp_path / "x.ndjson"
    p.write_text('{"id":"1","title":"t","turns":[]}\n' + line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        load_conversations(p)


@pytest.mark.parametrize(
    "name, data",
    [
        # Any JSON object used to count as one empty conversation, and an empty one passes.
        ("verify_report.json", {"total": 8, "failures": ["x"], "passed": False}),
        ("list.json", [{"name": "My gem"}]),
        ("ids.json", [{"id": "1", "name": "My gem"}, {"id": "2", "name": "Another"}]),
        ("line.ndjson", {"name": "My gem"}),
        ("gemini_chats", {"name": "My gem"}),
        ("text.json", "text"),
    ],
)
def test_json_that_is_not_an_export_is_rejected(tmp_path, name, data):
    p = tmp_path / name
    p.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=name):  # the message says which file it was
        load_conversations(p)


def test_legacy_flags_bytes_that_are_not_utf8(fixtures_dir, tmp_path):
    text = (fixtures_dir / "clean_sample.txt").read_text(encoding="utf-8")
    cyrillic = "".join(map(chr, (0x41F, 0x440, 0x438, 0x432, 0x456, 0x442)))
    p = tmp_path / "ansi.txt"
    p.write_bytes(text.replace("Explain recursion briefly.", cyrillic).encode("cp1251"))
    convs = parse_legacy_txt(p)
    assert [c.flags for c in convs] == [[], ["undecodable-text"], [], []]


def test_legacy_replacement_character_in_the_source_is_not_damage(fixtures_dir, tmp_path):
    # U+FFFD that was already in the chat is valid UTF-8: nothing was lost by reading it.
    text = (fixtures_dir / "clean_sample.txt").read_text(encoding="utf-8")
    p = tmp_path / "export.txt"
    p.write_bytes(text.replace("glucose", "gluc" + chr(0xFFFD) + "se").encode("utf-8"))
    assert all(c.flags == [] for c in parse_legacy_txt(p))


def test_legacy_flags_a_damaged_header(fixtures_dir, tmp_path):
    text = (fixtures_dir / "clean_sample.txt").read_text(encoding="utf-8")
    p = tmp_path / "damaged.txt"

    # Cut off inside the header of conversation 4: it was merged into conversation 3.
    p.write_text(text[: text.index("[id: bbbb000000000004]") + 8], encoding="utf-8")
    assert [c.flags for c in parse_legacy_txt(p)] == [[], [], ["broken-header"]]

    # Header 2 lost its id line: it was merged into conversation 1.
    p.write_text(text.replace("[id: bbbb000000000002]\n", ""), encoding="utf-8")
    assert [c.flags for c in parse_legacy_txt(p)] == [["broken-header"], [], []]

    # Header 1 lost its id line: conversation 1 is gone, the next one has to say so.
    p.write_bytes(BOM + text.lstrip("\n").replace("[id: bbbb000000000001]\n", "").encode("utf-8"))
    assert [c.flags for c in parse_legacy_txt(p)] == [["broken-header"], [], []]


def test_legacy_clean_and_crlf_files_have_no_damage_flags(fixtures_dir, tmp_path):
    for name in ("clean_sample.txt", "corrupted_sample.txt"):
        data = (fixtures_dir / name).read_bytes()
        p = tmp_path / name
        p.write_bytes(BOM + data.replace(b"\n", b"\r\n"))
        for path in (fixtures_dir / name, p):
            convs = parse_legacy_txt(path)
            assert len(convs) in (4, 8)
            assert all(c.flags == [] for c in convs)
