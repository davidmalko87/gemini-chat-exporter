# convert.py — Write conversations to per-file JSON + Markdown + a manifest.
# Author: David Malko

"""Convert normalized conversations into durable, human-readable output.

For each conversation we emit (toggleable):

* a **JSON** file — structured ``{id, title, turns:[{role,text}], ...}``;
* a **Markdown** file — readable transcript with David / Gemini headers.

Plus one **manifest.json** for the whole run: per-file SHA-256 checksums, body
hashes, counts, and a ``complete`` flag that is only true when an accompanying
verification passed. Tying ``complete`` to the verifier means the manifest can
never claim an export is sound while it is actually corrupt.

Output filenames are ASCII-safe (titles are slugified; non-Latin titles fall
back to the conversation id) so they are portable across Windows/macOS/Linux.
File *contents* are UTF-8 with LF line endings on every platform and preserve the
original text verbatim.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import __version__
from .models import ROLE_USER, Conversation

_SLUG_STRIP = re.compile(r"[^A-Za-z0-9]+")
_ID_STRIP = re.compile(r"[^A-Za-z0-9_-]+")
# The names convert() gives its per-conversation files: NNNN_<slug>.json / .md
_OUTPUT_NAME = re.compile(r"\d{4,}_.+\.(json|md)")


def _slug(title: str, fallback: str) -> str:
    s = _SLUG_STRIP.sub("-", title).strip("-").lower()
    return s[:40] or fallback


def _id_slug(conv_id: str) -> str:
    """The id as a file name part: "/", ".." or ":" must not lead out of the folder."""
    return _ID_STRIP.sub("-", conv_id).strip("-")[:80]


def write_file(path: Path, text: str, dry_run: bool = False) -> str:
    """Write text as UTF-8 and return the SHA-256 of the exact bytes in the file.

    Bytes, not text mode: Windows would turn every LF into CRLF, and the checksum in
    the manifest would match no file. Half an emoji (a lone surrogate) has no UTF-8
    form and becomes "?" instead of stopping the whole conversion.
    """
    data = text.encode("utf-8", errors="replace")
    if not dry_run:
        path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def conversation_to_markdown(conv: Conversation) -> str:
    """Render one conversation as a Markdown transcript."""
    lines: list[str] = [f"# {conv.title}".rstrip(), ""]
    meta = [f"id: `{conv.id}`"]
    if conv.created:
        meta.append(f"created: {conv.created}")
    if conv.source:
        meta.append(f"source: {conv.source}")
    if conv.flags:
        meta.append(f"flags: {', '.join(conv.flags)}")
    lines.append("> " + " | ".join(meta))
    lines.append("")
    for turn in conv.turns:
        speaker = "David" if turn.role == ROLE_USER else "Gemini"
        body = turn.text.strip() or "_(image or no text response)_"
        lines.append(f"## {speaker}")
        lines.append("")
        lines.append(body)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def convert(
    convs: list[Conversation],
    out_dir: str | Path,
    *,
    write_json: bool = True,
    write_markdown: bool = True,
    complete: bool | None = None,
    verification: dict | None = None,
    dry_run: bool = False,
) -> dict:
    """Write conversations to ``out_dir`` and return the manifest dict.

    Args:
        convs: conversations to write, in order.
        out_dir: destination directory (created if needed, unless dry_run).
        write_json / write_markdown: which per-conversation formats to emit.
        complete: value for the manifest ``complete`` flag. Pass the verifier's
            ``passed`` result; defaults to None ("unknown / not verified").
        verification: optional verifier summary embedded in the manifest.
        dry_run: compute the manifest but write nothing to disk.

    Returns:
        The manifest as a dict (also written to ``out_dir/manifest.json``).
    """
    out = Path(out_dir)
    if not dry_run:
        out.mkdir(parents=True, exist_ok=True)
        # The new manifest is written last. If this run breaks off (disk full), the one of an
        # earlier export, possibly with complete=true, must not vouch for the new files.
        (out / "manifest.json").unlink(missing_ok=True)

    entries: list[dict] = []
    seen_names: set[str] = set()
    for idx, conv in enumerate(convs, start=1):
        base = f"{idx:04d}_{_slug(conv.title, _id_slug(conv.id) or f'chat-{idx}')}"
        # Guarantee unique base names even when slugs collide.
        candidate, n = base, 1
        while candidate in seen_names:
            n += 1
            candidate = f"{base}-{n}"
        seen_names.add(candidate)

        entry: dict = {
            "index": idx,
            "id": conv.id,
            "title": conv.title,
            "turns": len(conv.turns),
            "body_sha256": conv.body_hash(),
            "flags": list(conv.flags),
        }
        if write_json:
            json_name = f"{candidate}.json"
            json_text = json.dumps(conv.to_dict(), ensure_ascii=False, indent=2)
            entry["json_file"] = json_name
            entry["json_sha256"] = write_file(out / json_name, json_text, dry_run)
        if write_markdown:
            md_name = f"{candidate}.md"
            md_text = conversation_to_markdown(conv)
            entry["md_file"] = md_name
            entry["md_sha256"] = write_file(out / md_name, md_text, dry_run)
        entries.append(entry)

    manifest = {
        "generated_by": f"gemini-chat-exporter {__version__}",
        "conversation_count": len(convs),
        "complete": complete,
        "verification": verification,
        "conversations": entries,
    }
    write_file(
        out / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2), dry_run
    )
    return manifest


def find_strays(out_dir: str | Path, manifest: dict) -> list[str]:
    """Names of converted files in ``out_dir`` that this manifest does not list.

    They come from an earlier export into the same folder. Files that do not look like
    our own output are none of our business and are not reported.
    """
    out = Path(out_dir)
    listed = {e.get(k) for e in manifest["conversations"] for k in ("json_file", "md_file")}
    found = {p.name for p in out.iterdir()} if out.is_dir() else set()
    return sorted(n for n in found - listed if _OUTPUT_NAME.fullmatch(n))
