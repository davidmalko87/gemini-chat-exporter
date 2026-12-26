# takeout.py — Import the authoritative Google Takeout "Gemini Apps" export.
# Author: David Malko

"""Schema-tolerant importer for Google Takeout's Gemini Apps activity.

Takeout is the *authoritative* route: Google generates it, so it cannot silently
re-save a stale page the way a DOM scraper can. The catch is that its schema
varies by account age and which surfaces you used, and it is under-documented.
So this importer is deliberately defensive and handles the two shapes seen in
the wild rather than assuming one fixed layout:

1. **My Activity array** — ``[ {header, title, titleUrl, time, ...}, ... ]``.
   Activity-log granularity: typically one record per prompt. The prompt is in
   ``title`` (often prefixed "Prompted "); the model response is frequently NOT
   present (My Activity is prompt-centric), and when it is, it is HTML in
   ``safeHtmlItem``. ``header`` and the prefix are translated into the language of the
   account. Records are put in order of time (an export may list the newest first) and
   grouped into a conversation by the ``/app/<id>`` link when there is one.

2. **Conversations object** — ``{"conversations": [ {title, create_time,
   entries|messages: [ {role|author, text|content}, ... ]}, ... ]}``. Richer:
   full multi-turn transcripts.

Accepts a ``.json`` file, a ``.zip`` Takeout archive, or an extracted directory.
Returns ``(conversations, stats)`` where ``stats`` honestly reports what Takeout
did and did not include (e.g. how many records had no response). Input that is not a
Gemini export is an error, never an empty or made-up conversation.
"""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections import defaultdict
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from .models import ROLE_MODEL, ROLE_USER, Conversation, Turn, clean_text

# Same rule as the userscript, so that the ids match in reconcile. Taking only the
# hexadecimal start would shorten "c_12ab" to "c" and merge different chats.
_APP_ID = re.compile(r"/app/(?:c/)?([^/?#\s]+)")
_PROMPTED_PREFIX = re.compile(r"^(prompted|asked|eingegebener prompt)\b[:\s]+", re.IGNORECASE)
# The product name inside a translated header ("Gemini-Apps" in a German export). Not
# followed by a dot: "gemini.com" is a web site in somebody's browsing history.
_GEMINI_NAME = re.compile(r"(?<![a-z])(gemini|bard)(?![a-z]|\.[a-z])", re.IGNORECASE)
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T")
# Line breaks around the text of a block element: a blank line, or just a new line.
_HTML_BREAKS = {
    "p": 2, "h1": 2, "h2": 2, "h3": 2, "h4": 2, "h5": 2, "h6": 2, "pre": 2, "hr": 2,
    "blockquote": 2, "ul": 2, "ol": 2, "table": 2, "div": 1, "li": 1, "tr": 1,
}


class _HtmlText(HTMLParser):
    """Collects the text of an HTML fragment, keeping the line breaks a browser shows."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._breaks = 0  # line breaks due before the next text
        self._line_start = True
        self._in_pre = False

    def _block(self, tag: str) -> None:
        """Start a new line at the edge of a block element."""
        if tag in _HTML_BREAKS:
            self._breaks = max(self._breaks, _HTML_BREAKS[tag])
            self._line_start = True

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._block(tag)
        if tag == "pre":
            self._in_pre = True
        elif tag == "br":
            self.parts.append("\n")
            self._line_start = True

    def handle_endtag(self, tag: str) -> None:
        self._block(tag)
        if tag == "pre":
            self._in_pre = False
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._in_pre:
            data = re.sub(r"[ \t\r\n\f]+", " ", data)
            if self._line_start:
                data = data.lstrip(" ")  # the indentation of the HTML source is not text
        if data:
            self.parts.append("\n" * self._breaks + data)
            self._breaks = 0
            self._line_start = False


def _html_to_text(html: str) -> str:
    """Plain text of a reply that Takeout stores as HTML."""
    # No real tag, but an escaped opening and closing one: the HTML was escaped once more.
    if "<" not in html and re.match(r"(?is)\s*&lt;[a-z].*&lt;/[a-z]", html):
        html = unescape(html)
    parser = _HtmlText()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts).strip()


def _norm_role(value: object) -> str:
    if value is not None and not isinstance(value, str):
        # Guessing would put the user's words into Gemini's mouth.
        raise ValueError(f"the role of a message is not a word: {value!r:.60}")
    v = (value or "").strip().lower()
    if v in ("user", "you", "human", "david"):
        return ROLE_USER
    return ROLE_MODEL


def _extract_app_id(record: dict) -> str | None:
    """The conversation id from the record's link, in ``titleUrl`` or in ``details``."""
    links = [record.get("titleUrl")]
    details = record.get("details")
    for detail in details if isinstance(details, list) else []:
        if isinstance(detail, dict):
            links += [detail.get("url"), detail.get("name")]
    for link in links:
        m = _APP_ID.search(str(link or ""))
        if m:
            return m.group(1)
    return None


def _is_gemini_record(record: dict) -> bool:
    """True when header or products name Gemini or Bard.

    A record without a header counts too, if it has the title and time of an activity. Without
    them it is something else, e.g. a list of Gems or a JSON export of this tool.
    """
    header = str(record.get("header") or "").strip()
    products = record.get("products")
    names = [header, *(products if isinstance(products, list) else [])]
    if any(_GEMINI_NAME.search(str(name)) for name in names):
        return True
    return not header and bool(record.get("title")) and bool(record.get("time"))


def _time_key(record: dict) -> str:
    """Sort key for a record; "" (file order) when it has no ISO-8601 time.

    Such times sort as text, except that "10:00:00Z" would follow "10:00:00.5Z".
    """
    time = str(record.get("time") or "")
    return time.rstrip("Z") if _ISO_TIME.match(time) else ""


def _pick_json(names: list[str], source: Path) -> str:
    """Choose the My Activity file among the .json files of an archive or a folder.

    A path that mentions Gemini is not enough: Takeout has a separate "Gemini" product
    (Gems), and JSON files attached to a chat are exported next to the activity. With
    several matches we ask instead of quietly importing the wrong one.
    """
    if not names:
        raise FileNotFoundError(f"No .json found in {source}")
    gemini = [n for n in names if "gemini" in n.lower()] or names
    activity = [n for n in gemini if Path(n).name.lower() == "myactivity.json"]
    matches = activity or gemini
    if len(matches) > 1:
        raise ValueError(
            f"{len(matches)} files in it could be the Gemini export. "
            f"Pass the right one instead: {', '.join(matches[:10])}"
        )
    return matches[0]


def _load_takeout_json(path: str | Path):
    """Return the parsed JSON from a file, a .zip archive, or a directory."""
    p = Path(path)
    if p.is_dir():
        names = sorted(str(c.relative_to(p)) for c in p.rglob("*.json"))
        p = p / _pick_json(names, p)
    elif p.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(p) as zf:
                names = sorted(n for n in zf.namelist() if n.lower().endswith(".json"))
                return json.loads(zf.read(_pick_json(names, p)).decode("utf-8-sig"))
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
            # RuntimeError: it has a password, or a compression method Python does not know.
            raise ValueError(f"not a readable .zip archive ({exc})") from exc
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _is_record_list(value: object) -> bool:
    """True for a list of JSON objects (or an empty list)."""
    return isinstance(value, list) and all(isinstance(r, dict) for r in value)


def import_takeout(path: str | Path) -> tuple[list[Conversation], dict]:
    """Import a Takeout export into normalized conversations + honest stats.

    Raises:
        ValueError: naming the file, if it is not a Gemini export or cannot be read.
    """
    try:
        return _from_json(_load_takeout_json(path))
    except ValueError as exc:
        raise ValueError(f"Cannot import {path}: {exc}") from exc


def _from_json(data: object) -> tuple[list[Conversation], dict]:
    """Dispatch on the shape of the parsed JSON."""
    if isinstance(data, dict):
        if _is_record_list(data.get("conversations")):
            return _from_conversations_form(data["conversations"])
        # Some exports wrap a single conversation or use a different top key.
        for key in ("items", "activities", "data"):
            if _is_record_list(data.get(key)):
                return _from_myactivity_form(data[key])
        if any(_is_record_list(data.get(key)) for key in ("entries", "messages", "turns")):
            return _from_conversations_form([data])
    if _is_record_list(data):
        return _from_myactivity_form(data)
    raise ValueError("Unrecognized Takeout JSON shape, this is not a Gemini export")


def _from_conversations_form(items: list) -> tuple[list[Conversation], dict]:
    convs: list[Conversation] = []
    without_response = 0
    for idx, it in enumerate(items):
        entries = it.get("entries") or it.get("messages") or it.get("turns") or []
        if not _is_record_list(entries):
            raise ValueError(f"conversation {idx + 1} has no readable list of messages")
        turns: list[Turn] = []
        for e in entries:
            role = _norm_role(e.get("role") or e.get("author"))
            text = clean_text(str(e.get("text") or e.get("content") or ""), strip_labels=False)
            turns.append(Turn(role=role, text=text))
        if not any(t.role == ROLE_MODEL and t.text.strip() for t in turns):
            without_response += 1
        cid = str(it.get("id") or it.get("conversation_id") or f"takeout-{idx}")
        convs.append(
            Conversation(
                id=cid,
                title=clean_text(str(it.get("title") or "(untitled)"), strip_labels=False),
                turns=turns,
                created=it.get("create_time") or it.get("created") or it.get("time"),
                source="takeout",
            )
        )
    if convs and not any(c.turns for c in convs):
        raise ValueError(f"None of the {len(convs)} conversations in it has any messages")
    stats = {
        "form": "conversations",
        "records": len(items),
        "conversations": len(convs),
        "without_response": without_response,
    }
    return convs, stats


def _from_myactivity_form(records: list) -> tuple[list[Conversation], dict]:
    gemini_records = [r for r in records if _is_gemini_record(r)]
    if records and not gemini_records:
        headers = sorted({str(r.get("header") or "no header") for r in records})
        raise ValueError(
            f"None of the {len(records)} activity records belongs to Gemini Apps "
            f"(found: {', '.join(headers[:5])}). Use the file from My Activity > Gemini Apps"
        )
    groups: defaultdict[str, list] = defaultdict(list)
    kept = 0
    # Sorting before grouping orders both the turns of a chat and the chats themselves.
    for r in sorted(gemini_records, key=_time_key):
        kept += 1
        cid = _extract_app_id(r) or f"activity-{len(groups)}-{kept}"
        groups[cid].append(r)

    convs: list[Conversation] = []
    without_response = 0
    for cid, recs in groups.items():
        turns: list[Turn] = []
        first_prompt = ""
        for r in recs:
            prompt = _PROMPTED_PREFIX.sub("", str(r.get("title") or "")).strip()
            if prompt:
                turns.append(Turn(role=ROLE_USER, text=clean_text(prompt, strip_labels=False)))
                first_prompt = first_prompt or prompt
            response = _extract_activity_response(r)
            if response:
                turns.append(Turn(role=ROLE_MODEL, text=clean_text(response, strip_labels=False)))
        if not any(t.role == ROLE_MODEL and t.text.strip() for t in turns):
            without_response += 1
        title = first_prompt[:80] if first_prompt else "(untitled)"
        created = next((r["time"] for r in recs if r.get("time")), None)
        flags = ["no-response"] if not any(t.role == ROLE_MODEL for t in turns) else []
        convs.append(
            Conversation(
                id=cid,
                title=clean_text(title, strip_labels=False),
                turns=turns,
                created=created,
                source="takeout",
                flags=flags,
            )
        )
    stats = {
        "form": "my-activity",
        "records": len(records),
        "kept": kept,
        "skipped_non_gemini": len(records) - kept,
        "conversations": len(convs),
        "without_response": without_response,
        "note": (
            "My Activity is prompt-centric; many records carry no model response. "
            "For full transcripts prefer the per-conversation Takeout export or the "
            "live userscript, and reconcile."
        ),
    }
    return convs, stats


def _extract_activity_response(record: dict) -> str:
    """Best-effort pull of a model response from a My Activity record.

    When My Activity has the response, public descriptions of real exports show it in
    ``safeHtmlItem`` (list of {html}). ``subtitles`` (list of {name}) and the free-form
    fields are fallbacks for other shapes.
    """
    items = record.get("safeHtmlItem")
    if isinstance(items, list):
        replies = [_html_to_text(str(i.get("html") or "")) for i in items if isinstance(i, dict)]
        joined = "\n\n".join(r for r in replies if r)
        if joined:
            return joined
    subs = record.get("subtitles")
    if isinstance(subs, list):
        texts = [str(s.get("name") or "") for s in subs if isinstance(s, dict)]
        joined = "\n".join(t for t in texts if t).strip()
        if joined:
            return joined
    for key in ("response", "answer", "description"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""
