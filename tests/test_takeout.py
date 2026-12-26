# tests/test_takeout.py — schema-tolerant Takeout import.
# Author: David Malko

"""Tests that both known Takeout shapes import and that non-Gemini rows drop."""

import json
import zipfile

import pytest

from gemini_export.takeout import import_takeout


def _record(title, time=None, app_id=None, **extra):
    record = {"header": "Gemini Apps", "title": title, "products": ["Gemini Apps"]}
    if time:
        record["time"] = time
    if app_id:
        record["titleUrl"] = f"https://gemini.google.com/app/{app_id}"
    return {**record, **extra}


def _import(tmp_path, data):
    path = tmp_path / "MyActivity.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return import_takeout(path)


def test_import_myactivity_array(fixtures_dir):
    convs, stats = import_takeout(fixtures_dir / "takeout_myactivity.json")
    assert stats["form"] == "my-activity"
    # Two Gemini rows kept, one "Search" row skipped.
    assert stats["skipped_non_gemini"] == 1
    assert len(convs) == 2
    ids = {c.id for c in convs}
    assert "cccc000000000001" in ids  # extracted from /app/<id>
    # First row had no response -> counted; second row had a subtitles response.
    assert stats["without_response"] == 1
    by_id = {c.id: c for c in convs}
    assert by_id["cccc000000000001"].first_user_prompt().startswith("What is the capital")
    assert any(t.role == "model" for t in by_id["cccc000000000002"].turns)


def test_import_conversations_form(fixtures_dir):
    convs, stats = import_takeout(fixtures_dir / "takeout_conversations.json")
    assert stats["form"] == "conversations"
    assert len(convs) == 2
    first = convs[0]
    assert first.id == "cccc000000000001"
    assert first.turns[0].role == "user"
    assert first.turns[1].role == "model"
    assert "Paris" in first.turns[1].text
    # Second uses author/content keys -> still normalized.
    second = convs[1]
    assert second.turns[0].role == "user"
    assert "calls itself" in second.turns[1].text


def test_takeout_conversations_all_have_responses(fixtures_dir):
    _convs, stats = import_takeout(fixtures_dir / "takeout_conversations.json")
    assert stats["without_response"] == 0


def test_reply_is_read_from_safe_html_item(fixtures_dir):
    convs, stats = import_takeout(fixtures_dir / "takeout_safehtml.json")
    assert stats["without_response"] == 0
    assert [c.flags for c in convs] == [[], []]
    assert [t.role for t in convs[0].turns] == ["user", "model"]
    assert convs[0].turns[0].text == "How do I list files?"
    assert convs[0].turns[1].text == "Use ls & friends:\n\nnames\nsizes in <bytes>"
    # The second record holds the same kind of HTML with every tag escaped once more.
    assert convs[1].turns[1].text == "Add -t & read <man ls>."


@pytest.mark.parametrize(
    "html, text",
    [
        ("<p>One</p><p>Two</p>", "One\n\nTwo"),
        ("a<br>b<br/>\n   c", "a\nb\nc"),
        ("a:<br>&nbsp;&nbsp;b", "a:\n  b"),
        ("<h2>Title</h2>\n<p>wrapped\nline</p>", "Title\n\nwrapped line"),
        ("<pre><code>if x:\n    y = 1\n</code></pre>after", "if x:\n    y = 1\n\nafter"),
        ("<table><tr><td>A</td><td>1</td></tr><tr><td>B</td><td>2</td></tr></table>", "A 1\nB 2"),
        ("<div>a</div><div>b</div> tail", "a\nb\ntail"),
        ("<p>a</p></pre><pre>b\nc</pre>", "a\n\nb\nc"),
        ("<p>Some <b>bold</b> and <i>slanted</i> text", "Some bold and slanted text"),
        ("Compare a &lt; b", "Compare a < b"),
        ("Use the &lt;b&gt; tag", "Use the <b> tag"),
        ("&lt;br&gt; breaks the line", "<br> breaks the line"),
        ("plain text", "plain text"),
    ],
)
def test_html_reply_becomes_text(tmp_path, html, text):
    convs, _ = _import(tmp_path, [_record("Prompted q", safeHtmlItem=[{"html": html}])])
    assert convs[0].turns[1].text == text


def test_safe_html_item_is_joined_and_wins_over_the_other_fields(tmp_path):
    items = [{"html": "<p>first</p>"}, {"html": ""}, {"other": 1}, {"html": "<p>second</p>"}]
    subtitles = [{"name": "Attached 1 file."}]
    convs, _ = _import(tmp_path, [
        _record("Prompted a", "2025-07-01T09:00:00Z", safeHtmlItem=items, subtitles=subtitles),
        _record("Prompted b", "2025-07-01T09:01:00Z", safeHtmlItem=[], subtitles=subtitles),
        _record("Prompted c", "2025-07-01T09:02:00Z", safeHtmlItem=None, answer="plain answer"),
    ])
    assert convs[0].turns[1].text == "first\n\nsecond"
    # Without a usable safeHtmlItem the older fallbacks still apply.
    assert convs[1].turns[1].text == "Attached 1 file."
    assert convs[2].turns[1].text == "plain answer"


@pytest.mark.parametrize(
    "header", ["Gemini Apps", "Gemini-Apps", "Applications Gemini", "Google Gemini", "Bard"]
)
def test_localized_header_is_recognized(tmp_path, header):
    record = _record("Eingegebener Prompt: Hallo", header=header, products=[header])
    convs, stats = _import(tmp_path, [record])
    assert (stats["kept"], stats["skipped_non_gemini"]) == (1, 0)
    assert convs[0].turns[0].text == "Hallo"


def test_products_identify_gemini_when_the_header_does_not(tmp_path):
    _, stats = _import(tmp_path, [_record("Prompted x", header="Aktywnosc")])
    assert stats["kept"] == 1


def test_other_products_are_still_skipped(tmp_path):
    others = [
        _record("Searched for gemini", header="Search", products=["Search"]),
        _record("Visited gemini.com", header="gemini.com", products=["Chrome"]),
        _record("Searched for a car", header="Lombardi", products=["Maps"]),
    ]
    convs, stats = _import(tmp_path, [*others, _record("Prompted hello")])
    assert stats["skipped_non_gemini"] == 3
    assert [c.title for c in convs] == ["hello"]


def test_export_without_any_gemini_record_is_an_error(tmp_path):
    records = [_record("Searched for cats", header="Search", products=["Search"])] * 2
    with pytest.raises(ValueError, match="None of the 2 .*Search"):
        _import(tmp_path, records)


def test_takeout_text_keeps_a_leading_you_said(tmp_path):
    # Screen-reader labels exist only on the page. Here the words are the user's own.
    prompt = "You said: Paris is the capital. Why?"
    convs, _ = _import(tmp_path, [_record(f"Prompted {prompt}")])
    assert convs[0].title == prompt
    assert convs[0].turns[0].text == prompt

    entries = [
        {"role": "user", "text": "You said the capital is Paris; what about Spain?"},
        {"role": "model", "text": "Gemini said\nnothing of the sort."},
    ]
    conversation = {"id": "c1", "title": "You said it best", "entries": entries}
    convs, _ = _import(tmp_path, {"conversations": [conversation]})
    assert convs[0].title == "You said it best"
    assert [t.text for t in convs[0].turns] == [e["text"] for e in entries]


def test_newest_first_export_is_put_in_order(tmp_path):
    convs, _ = _import(tmp_path, [
        _record("Prompted another chat", "2025-06-01T10:20:00.000Z", "cccc000000000002"),
        _record("Prompted THIRD", "2025-06-01T10:00:00.500Z", "cccc000000000001"),
        _record("Prompted SECOND", "2025-06-01T10:00:00Z", "cccc000000000001"),
        _record("Prompted FIRST", "2025-06-01T09:59:59.900Z", "cccc000000000001"),
    ])
    assert [c.title for c in convs] == ["FIRST", "another chat"]
    assert [t.text for t in convs[0].turns] == ["FIRST", "SECOND", "THIRD"]
    assert convs[0].created == "2025-06-01T09:59:59.900Z"


def test_records_without_a_readable_time_keep_the_file_order(tmp_path):
    records = [
        _record("Prompted one", None, "cccc000000000001"),
        _record("Prompted two", "Mar 1, 2025", "cccc000000000001"),
        _record("Prompted three", "Apr 1, 2024", "cccc000000000001"),
    ]
    convs, _ = _import(tmp_path, records)
    assert [t.text for t in convs[0].turns] == ["one", "two", "three"]


@pytest.mark.parametrize(
    "data",
    [
        {"gems": [{"name": "My gem"}]}, {}, {"conversations": 5}, {"entries": "text"}, [1, 2],
        "text",
        # Lists of objects that hold neither activities nor messages.
        [{"name": "My gem", "description": "Helps me"}],
        {"conversations": [{"name": "My gem"}]},
        # Who said this? A guess would put the user's words into Gemini's mouth.
        {"messages": [{"author": {"role": "user"}, "content": "q"}]},
        # A JSON export of this tool: only its titles would be read, and the replies lost.
        [{"id": "1", "title": "Chat", "turns": [{"role": "user", "text": "q"}]}],
    ],
)
def test_json_that_is_not_a_takeout_export_is_rejected(tmp_path, data):
    with pytest.raises(ValueError):
        _import(tmp_path, data)


def test_record_without_a_header_still_counts(tmp_path):
    _, stats = _import(tmp_path, [{"title": "Prompted hello", "time": "2025-06-01T10:00:00Z"}])
    assert stats["kept"] == 1


def test_unreadable_side_fields_do_not_stop_the_import(tmp_path):
    convs, _ = _import(tmp_path, [_record("Prompted a", details=5, subtitles=[{"name": None}])])
    assert [(t.role, t.text) for t in convs[0].turns] == [("user", "a")]


def test_single_conversation_object_still_imports(tmp_path):
    convs, _ = _import(tmp_path, {"id": "c1", "messages": [{"author": "User", "content": "hi"}]})
    assert [t.text for t in convs[0].turns] == ["hi"]


def _archive(tmp_path, files):
    """The same files as an extracted folder and as a .zip."""
    folder = tmp_path / "gemini-backup"
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    archive = tmp_path / "takeout.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, json.dumps(data))
    return folder, archive


def test_archive_prefers_my_activity_over_other_gemini_files(tmp_path):
    sources = _archive(tmp_path, {
        "Takeout/Chrome/Bookmarks.json": {"roots": []},
        "Takeout/Gemini/gems.json": {"gems": []},
        # A JSON file the user attached to a chat is exported next to the activity.
        "Takeout/My Activity/Gemini Apps/config-1a2b.json": {"debug": True},
        "Takeout/My Activity/Gemini Apps/MyActivity.json": [_record("Prompted real prompt")],
        "Takeout/My Activity/Search/MyActivity.json": [_record("Searched", header="Search")],
    })
    for source in sources:
        convs, _ = import_takeout(source)
        assert [c.title for c in convs] == ["real prompt"]


def test_archive_with_a_localized_file_name_imports(tmp_path):
    activities = "Aktivit" + chr(0xE4) + "ten"  # the German name of the same file
    name = f"Takeout/Meine {activities}/Gemini-Apps/Meine{activities}.json"
    for source in _archive(tmp_path, {name: [_record("Prompted hello", header="Gemini-Apps")]}):
        convs, _ = import_takeout(source)
        assert [c.title for c in convs] == ["hello"]


def test_archive_with_several_candidates_lists_them(tmp_path):
    sources = _archive(tmp_path, {
        "a/Gemini Apps/MyActivity.json": [_record("Prompted a")],
        "b/Gemini Apps/MyActivity.json": [_record("Prompted b")],
    })
    for source in sources:
        with pytest.raises(ValueError, match="(?s)a.Gemini Apps.*b.Gemini Apps"):
            import_takeout(source)


def test_archive_without_json_and_broken_archive_are_clear_errors(tmp_path):
    folder, archive = _archive(tmp_path, {"readme.txt": "x"})
    for source in (folder, archive):
        with pytest.raises(FileNotFoundError, match="No .json"):
            import_takeout(source)
    archive.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="takeout.zip"):
        import_takeout(archive)


def test_archive_that_cannot_be_unpacked_is_a_clear_error(tmp_path):
    archive = tmp_path / "takeout.zip"
    prompts = [_record(f"Prompted {i * 7919 % 10007}") for i in range(500)]
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gemini Apps/MyActivity.json", json.dumps(prompts))
    healthy = archive.read_bytes()
    entry = healthy.index(b"PK\x01\x02")  # its record in the table of contents
    damaged = healthy[:120] + b"\xff" * 40 + healthy[160:]
    locked = healthy[:6] + b"\x01" + healthy[7 : entry + 8] + b"\x01" + healthy[entry + 9 :]
    for data in (damaged, locked):
        archive.write_bytes(data)
        with pytest.raises(ValueError, match="takeout.zip: not a readable .zip"):
            import_takeout(archive)


def test_utf8_bom_is_ignored(tmp_path):
    data = b"\xef\xbb\xbf" + json.dumps([_record("Prompted hello")]).encode("utf-8")
    folder = tmp_path / "Gemini Apps"
    folder.mkdir()
    (folder / "MyActivity.json").write_bytes(data)
    archive = tmp_path / "takeout.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Gemini Apps/MyActivity.json", data)
    for source in (folder / "MyActivity.json", folder, archive):
        assert len(import_takeout(source)[0]) == 1


def test_conversation_link_in_details_groups_the_prompts(tmp_path):
    link = "https://gemini.google.com/app/cccc000000000001"
    convs, _ = _import(tmp_path, [
        _record("Prompted one", "2025-06-01T10:00:00Z", details=[{"name": "Chat", "url": link}]),
        _record("Prompted two", "2025-06-01T10:01:00Z", details=[{"name": link}]),
    ])
    assert [(c.id, len(c.turns)) for c in convs] == [("cccc000000000001", 2)]


def test_ids_that_are_not_hexadecimal_are_not_cut_short(tmp_path):
    # Reading only the hexadecimal start would give both chats the id "c" and merge them.
    records = [_record("Prompted a", None, "c_12xy"), _record("Prompted b", None, "c/34zz?hl=en")]
    convs, _ = _import(tmp_path, records)
    assert [c.id for c in convs] == ["c_12xy", "34zz"]
