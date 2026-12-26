# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.4] - 2026-12-26

An audit release: the tool now says so when an export is incomplete, instead of passing it.
If you run it from cron or Jenkins, read **Changed** first.

### Changed

- **A chat the userscript marked `failed` now fails the verification.** It used to be
  only a "no model text" warning. Chats saved while the page was still changing
  (`needs-review`) get a warning of their own.
- **`--convert` and `--import-takeout` exit with 1** when the verification fails or the
  export is empty. The files are still written, with `complete: false`.
- **Wrong usage exits with 2** instead of reporting success: an empty path
  (`--verify "$EXPORT"` with `EXPORT` unset, also for `--out`), options without an action,
  `--json-only` together with `--md-only`, `--dup-ratio` outside 0..1.
- A number in `.env` that cannot be read (`DUP_RATIO_FAIL=0,05`, `MIN_RUN=7.0`) is an error;
  it used to be replaced by the default without a word.
- `--dry-run` really writes nothing: `--verify` and `--reconcile` skip their report too.
- An unreadable or unknown input file gives one clear line instead of a Python traceback.
- Takeout chats are numbered from the oldest to the newest. Import into an empty folder:
  the file names differ from those of an earlier import.
- Converting into a folder that holds files of an earlier export prints a warning.
  Nothing is deleted.
- Userscript: the save dialog opens right after the click. A run that skips saved chats
  suggests a file name with date and time, so it does not replace your first capture. After
  a download the script asks whether the file arrived. The first run after the update asks
  once about the chats that an older version remembered as saved.

### Fixed

- **Userscript: an interrupted run no longer loses chats.** Chats were remembered as saved
  before the file was on disk, so the next run skipped them. Now they count as saved only
  once the file is there, and an error halfway still delivers what was captured. If a run
  of v0.1.3 or older was interrupted, answer Cancel when the script asks about its chats.
- **Userscript and console snippet:** the first chat of a run could be saved with the text
  of the chat that was on screen before. A slow chat list was cut off after about 4 seconds
  and a very long one (thousands of chats) after 400 steps, so later chats were missing
  without a word. Neighbouring chats that start with the same message were marked `failed`;
  they are now saved with the flag `needs-review`, which takes 20 seconds each.
- Userscript: with a long chat list the save dialog never appeared and everything was kept
  in memory until the end. The final message counted chats of earlier runs as saved; it now
  counts this run only and names the number of chats in the list. The retry after a
  duplicate page now saves what it read (a latent bug, no known wrong export).
- Console snippet: after the sidebar had collapsed and reopened, chats further down the
  list were marked `failed`; in a very long list the userscript did so as well.
- **Takeout: replies stored as HTML (`safeHtmlItem`) are imported**, as are exports in other
  languages (`Gemini-Apps`), exports that list the newest activity first and the chat link
  in `details`. These shapes come from public descriptions, not from a file we could test.
- Takeout: chats that consist of the same short prompt ("continue") are no longer reported
  as corruption. Text that starts with "You said" or "Gemini said" is kept (also in the
  userscript). Any other JSON file is an error, not an empty chat, and a `.zip` or folder
  with several candidates lists them instead of taking the first. Chats whose id is not
  hexadecimal are no longer merged.
- **The checksums in `manifest.json` match the files on Windows.** All output files now have
  LF line endings there as well.
- **Code in chats keeps its indentation.** Every line used to be reduced to at most one
  leading space. Importing a Takeout or old `.txt` file again brings it back; chats captured
  with the userscript have to be captured again (answer Cancel when it asks about the chats
  of the older version).
- One unusual character no longer makes a whole export unreadable: a Unicode line separator,
  half an emoji, or a byte order mark at the start of the file (Windows PowerShell).
- `--verify` and `--convert` reject a JSON file that is not a chat export, also a Takeout
  file. It used to pass as one or more empty chats.
- A conversion that breaks off (disk full) no longer leaves the `manifest.json` of an earlier
  export, possibly with `complete: true`, beside the new files.
- An empty `OUTPUT_ROOT=` in `.env` means `./out`; it used to mean the current folder.
- Old `.txt` exports: a damaged chat header (for example a file cut off there) or text
  that is not UTF-8 fails the verification.
- `--reconcile` lists chats marked `failed`, not only duplicated ones.
- A chat id with characters like `/` or `:` can no longer write outside the output folder.
- The interactive menu shows and writes the same as the command line, and an unreadable file
  leads back to the menu instead of ending it.

### Added

- `pip install -e ".[dev]"` for development (`[test]` still works). CI also runs on Windows
  and on Python 3.14 and 3.15.

## [0.1.3] - 2026-06-27

### Fixed

- **Exports stalled partway with a runaway FAIL count** (e.g. "233/542 (FAIL 50)").
  Diagnosed live: on a long run the left sidebar can collapse mid-export (a very
  large conversation spikes memory and the SPA sheds the list), dropping every
  `a[href^="/app/"]` anchor. Navigation then fell back to a URL change, which
  Gemini renders as a blank shell, so each remaining chat burned the full ~20s
  timeout and was marked FAIL. Now `navigateTo()` calls `ensureSidebarOpen()`
  first (re-opens the rail if it collapsed) and falls back to scrolling the list
  to bring the target anchor into view; if no clickable anchor can be found the
  chat is marked failed immediately instead of grinding for 20s on a blank shell.
  Verified live: recovered from a forced collapse and navigated to conversation
  #500 of 542.

## [0.1.2] - 2026-06-27

### Fixed

- **Userscript collected only a partial list (e.g. 333 of 540+ chats).** Confirmed
  live: Gemini's chat list is **lazy-paginated** - only the first few hundred
  conversations load initially, and scrolling to the bottom fetches the next page.
  The previous scroll-then-snapshot stopped early (during a pagination pause) and
  captured a single incomplete snapshot. The exporter now harvests with
  `harvestConversations()`: it repeatedly jumps to the bottom and **accumulates
  ids across scroll steps** until no new ones appear for several rounds.
- Navigation now re-finds a live sidebar anchor by id at click time (a stored
  element can go stale after scrolling, and a direct `/app/{id}` load renders only
  the shell, so clicking a live anchor is required).

## [0.1.1] - 2026-06-27

### Fixed

- **Userscript "No conversation links found" on a collapsed sidebar.** Verified
  empirically against a live account: when Gemini's left sidebar is collapsed it
  renders **zero** `a[href^="/app/"]` anchors, so the exporter found nothing and
  (correctly) failed loud. The selectors were never broken. The exporter now runs
  `ensureListLoaded()` first - it opens the sidebar, expands the "Recent" section,
  and scrolls the virtualized list to materialize every conversation before
  collecting. The error message now tells the user to open the sidebar.
- **Harden the render-wait against transient DOM accumulation.** During SPA
  navigation Gemini briefly leaves stale conversation containers in the DOM; the
  stability check now requires the container *count* (not just text length) to be
  stable across reads, so a conversation is never scraped mid-transition.

## [0.1.0] - 2026-06-27

Initial release. Born out of a real incident: a previous DOM-scraper run silently
overwrote ~280 of 473 conversations with a single duplicated stub and reported
"zero errors". This release is built so that can never happen unnoticed again.

### Added

- **Hardened userscript** (`userscript/gemini-chat-exporter.user.js`) and a
  **console-snippet** fallback that export all Gemini conversations to NDJSON with:
  - content-identity validation (URL id + first prompt must match the target and
    differ from the previous conversation before scraping);
  - a post-scrape duplicate-body guard that marks a conversation FAILED instead of
    saving a stale stub;
  - streaming writes (File System Access API) instead of one giant in-memory string;
  - resume via `localStorage`; fail-loud on missing selectors.
- **Python verifier** (`gemini-export --verify` / `--validate`) that audits any
  export for duplicate bodies, duplicate ratio over threshold, contiguous
  same-body runs, duplicate/missing ids, and empty/image-only bodies; exits
  non-zero on failure for cron/CI.
- **Schema-tolerant Google Takeout importer** (`--import-takeout`) handling both the
  My Activity array form and the conversations object form.
- **Converters** (`--convert`) to per-conversation JSON + Markdown plus a
  `manifest.json` with SHA-256 checksums and a `complete` flag tied to verification.
- **Reconcile** (`--reconcile`) to diff a scraper export against Takeout and flag
  which corrupt conversations are recoverable.
- Interactive menu and CLI sharing one codebase; UTF-8-safe console.
- Offline pytest suite (40 tests) including a regression that proves the verifier
  flags the exact corruption that broke the previous run; ruff lint; CI matrix on
  Python 3.10-3.13 plus a `node --check` of the userscript.

[0.1.4]: https://github.com/davidmalko87/gemini-chat-exporter/releases/tag/v0.1.4
[0.1.3]: https://github.com/davidmalko87/gemini-chat-exporter/releases/tag/v0.1.3
[0.1.2]: https://github.com/davidmalko87/gemini-chat-exporter/releases/tag/v0.1.2
[0.1.1]: https://github.com/davidmalko87/gemini-chat-exporter/releases/tag/v0.1.1
[0.1.0]: https://github.com/davidmalko87/gemini-chat-exporter/releases/tag/v0.1.0
