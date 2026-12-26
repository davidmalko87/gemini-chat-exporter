# tests/test_userscript.py — static checks on the browser scripts.
# Author: David Malko

"""There is no JavaScript engine in the test environment, so these tests only read the source.

They pin the version number, the order of the steps that decide whether an interrupted run
loses chats, and a few rules whose absence lost chats before. The behavior itself has to be
tried in a browser (see CONTRIBUTING.md).
"""

import re
from pathlib import Path

import pytest

from gemini_export import __version__

ROOT = Path(__file__).parent.parent
USERSCRIPT = (ROOT / "userscript" / "gemini-chat-exporter.user.js").read_text(encoding="utf-8")
SNIPPET = (ROOT / "userscript" / "console-snippet.js").read_text(encoding="utf-8")
both_scripts = pytest.mark.parametrize("source", [USERSCRIPT, SNIPPET], ids=["user.js", "snippet"])


def _run_export() -> str:
    """Source of runExport(), the function behind the button."""
    start = USERSCRIPT.index("async function runExport(")
    return USERSCRIPT[start : USERSCRIPT.index("\n  }\n", start)]


def test_version_is_the_same_everywhere():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'(?m)^version = "(.+)"$', pyproject).group(1) == __version__
    assert re.search(r"(?m)^// @version\s+(\S+)$", USERSCRIPT).group(1) == __version__


def test_chats_count_as_saved_only_after_the_file_is_closed():
    source = _run_export()
    assert USERSCRIPT.count("persistSavedIds(") == 2  # its definition and one call
    assert source.index("await writer.close()") < source.index("persistSavedIds(")


def test_save_dialog_opens_before_the_chat_list_is_loaded():
    # The browser allows the dialog only for a few seconds after the click.
    source = _run_export()
    assert source.index("makeWriter(") < source.index("captureAll(")
    assert "harvestConversations(" not in source


def test_ids_remembered_by_an_older_version_are_not_trusted_unasked():
    # Up to 0.1.3 they were stored before the file was: an interrupted run left them in no file.
    source = _run_export()
    asked = source.index("!localStorage.getItem(CONFIG.storageCheckedKey)")
    assert source.index("makeWriter(") < asked < source.index("savedIds.clear()")
    assert source.index("savedIds.clear()") < source.index("captureAll(")
    assert "localStorage.setItem(CONFIG.storageCheckedKey" in USERSCRIPT


def test_question_about_the_download_waits_for_the_user():
    # In a background tab Chrome answers confirm() with "no" itself and shows nothing.
    source = _run_export()
    assert source.index("while (!document.hasFocus())") < source.index("const arrived = confirm(")


@both_scripts
def test_loading_the_list_ends_only_when_nothing_new_comes(source):
    # A limit on the rounds cut off a list of several thousand chats, and the clock jumps when
    # the computer sleeps. Both ended in "Done" with chats missing.
    start = source.index("lastHeight = 0")
    loop = source[start : source.index("scroller.scrollTop = 0", start)]
    assert re.search(r"while \(quiet < [\w.]+\)", loop)
    assert "Date.now" not in loop
    assert not re.search(r"for \(let \w+ = 0; \w+ < \d", source)  # nor on the search for a link


@both_scripts
def test_same_first_prompt_alone_does_not_fail_a_chat(source):
    # Chats that all start with "hi" would fail on every run, however often it is repeated.
    assert source.count("maybeSameChat(") + source.count("maybeSameChat =") == 2


@pytest.mark.parametrize("name", ["gemini-chat-exporter.user.js", "console-snippet.js"])
def test_scripts_are_plain_ascii(name):
    # They are pasted into a console or served raw, where the encoding is a guess.
    assert (ROOT / "userscript" / name).read_bytes().isascii()
