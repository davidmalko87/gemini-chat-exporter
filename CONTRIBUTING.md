# Contributing

Thanks for helping keep this tool trustworthy. The whole point of the project is
that it **never silently produces a corrupt or incomplete backup**, so the bar for
changes is "prove it, don't assume it".

## Ground rules

- **Never commit personal data.** No real conversation exports, `.env` files,
  logs, Takeout archives, or output directories. They are gitignored; run
  `git status` before every commit and confirm nothing sensitive is staged.
- **Test fixtures are synthetic.** Anything under `tests/fixtures/` must be made-up
  content, never a real chat.
- **ASCII-only console output.** Conversation data is UTF-8 in files, but anything
  printed to the terminal must survive a Windows code page (the CLI reconfigures
  stdout to UTF-8 defensively; keep report text ASCII regardless).
- **Keep it local.** No servers, credentials, API tokens, or telemetry.

## Development

```bash
python -m venv .venv            # then activate it
pip install -e ".[dev]"
ruff check .
pytest -q
python main.py --verify tests/fixtures/corrupted_sample.txt   # should FAIL (exit 1)
```

If you touch the userscript, syntax-check it the way CI does:

```bash
node --check userscript/gemini-chat-exporter.user.js
node --check userscript/console-snippet.js
```

`tests/test_userscript.py` only reads the source: version, plain ASCII, order of the save
steps and a few more rules. Try the rest in a browser, on a mock page with the same
selectors: a full run, a tab closed halfway followed by a second run, a page that goes on
showing the previous chat for a few seconds, chats that all start with the same message, and
a list of several thousand chats.

## Selectors break - that's expected

Gemini is an undocumented Angular SPA. When Google changes the DOM, update the
selectors in `userscript/gemini-chat-exporter.user.js` (the `CONFIG` block) and
the console snippet. The tool is designed to **fail loudly** when selectors stop
matching rather than emit empty output - keep that behavior.

## Versioning policy

Semantic Versioning. To release:

1. Bump the version in `gemini_export/__init__.py`, `pyproject.toml` **and** the
   `@version` line of the userscript (a test checks that they match), and where the two
   READMEs mention it.
2. Add a `## [X.Y.Z]` section to `CHANGELOG.md`.
3. Open a PR; once merged, draft a GitHub Release with tag `vX.Y.Z` (the leading
   `v` matters) targeting `master`, body = the changelog section. Publishing the
   release triggers `publish.yml` (PyPI trusted publishing).

Do not bump the version again after tagging.
