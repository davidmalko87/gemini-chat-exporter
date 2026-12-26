# menu.py — Interactive menu for the Gemini export toolkit.
# Author: David Malko

"""A small interactive menu for users who would rather not type CLI flags.

It is intentionally thin: it just gathers a path or two and calls the CLI's own command
functions, so both front ends check, print and write the same things. An error is shown
and leads back to the menu. All prompts and output are ASCII-only.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from . import __version__
from .cli import (
    build_parser,
    cmd_convert,
    cmd_import_takeout,
    cmd_reconcile,
    cmd_verify,
    configure_console,
)
from .config import ExportConfig, load_config

_MENU = f"""
==================================================
  Gemini Chat Exporter v{__version__}
==================================================
  --- Verify ---
  1) Verify / audit an export for corruption
  --- Import & convert ---
  2) Import a Google Takeout export
  3) Convert an export to JSON + Markdown
  --- Reconcile ---
  4) Reconcile a scraper export against Takeout
  0) Exit
"""


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip().strip('"').strip("'")
    except (EOFError, KeyboardInterrupt):
        return ""


def _run(command: Callable[..., int], cfg: ExportConfig, **answers) -> None:
    """Run a CLI command with the CLI's default options plus the user's answers."""
    args = build_parser().parse_args([])
    vars(args).update(answers)
    try:
        command(args, cfg)
    except (OSError, ValueError) as exc:
        print(f"  [!] {exc}")


def run_menu() -> int:
    """Run the interactive menu loop. Returns a process exit code."""
    configure_console()
    try:
        cfg = load_config()
    except ValueError as exc:
        print(f"[!] {exc}")
        return 2
    while True:
        print(_MENU)
        choice = _ask("  Select> ")
        if choice in ("0", "", "q", "exit"):
            print("Bye.")
            return 0
        if choice == "1":
            path = _ask("  Path to export: ")
            if not _exists(path):
                continue
            _run(cmd_verify, cfg, path=path)
        elif choice == "2":
            path = _ask("  Path to Takeout (.json/.zip/dir): ")
            if not _exists(path):
                continue
            out = _ask(f"  Output dir [{cfg.output_root}]: ")
            _run(cmd_import_takeout, cfg, path=path, out=out)
        elif choice == "3":
            path = _ask("  Path to export: ")
            if not _exists(path):
                continue
            out = _ask(f"  Output dir [{cfg.output_root}]: ")
            _run(cmd_convert, cfg, path=path, out=out)
        elif choice == "4":
            scraper = _ask("  Path to scraper export: ")
            takeout = _ask("  Path to Takeout export: ")
            if not _exists(scraper) or not _exists(takeout):
                continue
            _run(cmd_reconcile, cfg, reconcile=[scraper, takeout])
        else:
            print("  Unknown choice.")


def _exists(path: str) -> bool:
    if path and Path(path).exists():
        return True
    print(f"  [!] Not found: {path!r}")
    return False
