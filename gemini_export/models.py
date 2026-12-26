# models.py — Core data model for Gemini conversations.
# Author: David Malko

"""Data model shared by every parser, the verifier, and the converters.

A :class:`Conversation` is the normalized in-memory shape that every input
source (live scraper NDJSON, legacy plaintext, Google Takeout JSON) is mapped
to. Keeping one model means the verifier and converters never need to know
where the data came from.

The body hash (see :meth:`Conversation.body_hash`) is the single most important
thing in this whole tool: it is how we detect the silent duplicate-stub
corruption that wrecked the previous export. Two *different* conversations that
share an identical, non-empty body hash are the fingerprint of a scraper that
re-saved a stale page instead of the conversation it claimed to.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# Roles are normalized to these two values everywhere.
ROLE_USER = "user"
ROLE_MODEL = "model"

# Not at the start of a line: there it is the indentation of code.
_WS_RUN = re.compile(r"(?<=\S)[ \t]+")
_NL_RUN = re.compile(r"\n{3,}")
# Screen-reader / a11y labels Gemini injects that are not real content. They stand on a
# line of their own or end in a colon; "You said it yourself" is somebody's sentence.
_SR_LABELS = re.compile(r"^(you said|gemini said)\s*(?:[:\n]\s*|$)", re.IGNORECASE)

# No-break spaces Gemini's DOM sometimes emits, normalized to plain spaces.
# Built from code points so the source file stays pure ASCII.
_NBSP = chr(0xA0)  # U+00A0 no-break space
_NARROW_NBSP = chr(0x202F)  # U+202F narrow no-break space


def clean_text(text: str, *, strip_labels: bool = True) -> str:
    """Normalize scraped text without altering meaningful content.

    - Strips leading "You said" / "Gemini said" screen-reader labels (they exist only on
      the page: pass ``strip_labels=False`` for text from any other source).
    - Replaces no-break spaces (U+00A0 / U+202F) with normal spaces.
    - Collapses runs of spaces/tabs inside a line (indentation stays) and 3+ newlines.
    - Trims trailing whitespace on each line and the ends.

    Pure and deterministic so it can be unit-tested offline.
    """
    if not text:
        return ""
    text = text.replace(_NBSP, " ").replace(_NARROW_NBSP, " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.lstrip()
    if strip_labels:
        text = _SR_LABELS.sub("", text)
    # Trim trailing spaces per line, collapse inner space runs.
    lines = [_WS_RUN.sub(" ", ln).rstrip() for ln in text.split("\n")]
    text = "\n".join(lines)
    text = _NL_RUN.sub("\n\n", text)
    return text.strip()


def _to_text(value: object) -> str:
    """A JSON null means "no text", not the word "None"."""
    return "" if value is None else str(value)


@dataclass
class Turn:
    """One message in a conversation."""

    role: str  # ROLE_USER or ROLE_MODEL
    text: str

    def is_empty(self) -> bool:
        return not self.text.strip()


@dataclass
class Conversation:
    """A single Gemini conversation, normalized across all sources."""

    id: str
    title: str
    turns: list[Turn] = field(default_factory=list)
    created: str | None = None  # ISO-8601 string if known
    source: str = ""  # "scraper" | "takeout" | "legacy-txt"
    flags: list[str] = field(default_factory=list)  # e.g. "needs-review"

    # -- derived views -----------------------------------------------------

    def body_text(self) -> str:
        """Canonical body used for duplicate detection and hashing.

        Includes every turn (role + text) so that two conversations are
        considered identical only when their *entire* exchange matches. This
        is deliberately strict: it is what catches the stale-stub bug.
        """
        return "\n".join(f"{t.role}: {t.text.strip()}" for t in self.turns).strip()

    def body_hash(self) -> str:
        """SHA-256 of the canonical body (full hex digest)."""
        # errors="replace": half an emoji (a lone surrogate) has no UTF-8 form.
        return hashlib.sha256(self.body_text().encode("utf-8", errors="replace")).hexdigest()

    def first_user_prompt(self) -> str:
        """First user turn text — used by the scraper's content-identity check."""
        for t in self.turns:
            if t.role == ROLE_USER and t.text.strip():
                return t.text.strip()
        return ""

    def is_body_empty(self) -> bool:
        """True when there is no model text at all (e.g. image-only replies)."""
        return all(t.role != ROLE_MODEL or t.is_empty() for t in self.turns)

    def to_dict(self) -> dict:
        """Plain-dict form for JSON output."""
        d: dict = {
            "id": self.id,
            "title": self.title,
            "turns": [{"role": t.role, "text": t.text} for t in self.turns],
        }
        if self.created:
            d["created"] = self.created
        if self.source:
            d["source"] = self.source
        if self.flags:
            d["flags"] = list(self.flags)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Conversation:
        """Inverse of :meth:`to_dict`; tolerant of missing optional fields.

        Raises:
            ValueError: if ``d`` is JSON of some other shape. Reading it as an empty
                conversation would let any JSON file pass the verification.
        """
        # Every version of the scrapers and of to_dict() writes "turns", even an empty list.
        if not isinstance(d, dict) or "turns" not in d:
            raise ValueError(
                "this is not a conversation (no turns). A Takeout file needs --import-takeout"
            )
        raw_turns = d.get("turns") or []
        if not isinstance(raw_turns, list) or not all(isinstance(t, dict) for t in raw_turns):
            raise ValueError("the turns of a conversation are not a list of objects")
        flags = d.get("flags") or []
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
            raise ValueError("the flags of a conversation are not a list of words")
        turns = [
            Turn(role=_to_text(t.get("role")), text=_to_text(t.get("text")))
            for t in raw_turns
        ]
        return cls(
            id=_to_text(d.get("id")),
            title=_to_text(d.get("title")),
            turns=turns,
            created=d.get("created"),
            source=_to_text(d.get("source")),
            flags=list(flags),
        )
