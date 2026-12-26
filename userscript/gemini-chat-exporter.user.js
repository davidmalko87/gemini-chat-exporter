// ==UserScript==
// @name         Gemini Chat Exporter
// @namespace    https://github.com/davidmalko87/gemini-chat-exporter
// @version      0.1.4
// @description  Export all your Google Gemini conversations to NDJSON, with content-identity validation so it can never silently save a stale/duplicate page.
// @author       David Malko
// @match        https://gemini.google.com/*
// @run-at       document-idle
// @grant        none
// @license      MIT
// @homepageURL  https://github.com/davidmalko87/gemini-chat-exporter
// @supportURL   https://github.com/davidmalko87/gemini-chat-exporter/issues
// ==/UserScript==

/*
 * WHY THIS EXISTS / WHAT BROKE BEFORE
 * -----------------------------------
 * A previous exporter checked only that the extracted *text length* stabilized
 * before scraping. Under memory pressure the Gemini SPA kept showing the
 * previously loaded conversation, so the loop scraped that same stale body into
 * hundreds of slots and reported "zero errors" (zero exceptions != zero wrong
 * content). ~280 of 473 conversations were silently overwritten with one stub.
 *
 * The fixes baked in here:
 *   1. CONTENT-IDENTITY VALIDATION: after navigating, we do not scrape until the
 *      URL id matches the target AND the first user prompt is non-empty AND it
 *      differs from what was on screen before (and from the last saved conversation).
 *      Chats that start with the same prompt are told apart by the rest of their text,
 *      only after the full waiting time and with the flag needs-review.
 *   2. POST-SCRAPE DUPLICATE GUARD: we hash each body; if it equals the previous
 *      conversation's body we retry once, then mark the conversation FAILED
 *      rather than saving the stale stub.
 *   3. STREAMING WRITES: each conversation goes straight to a temporary file (File
 *      System Access API) instead of accumulating one giant in-memory string. The
 *      browser puts it in place when the run ends; an interrupted run leaves no data.
 *   4. RESUME: saved ids are remembered in localStorage and skipped. A chat counts as
 *      saved only once the file that holds it is on disk, not when it was scraped. The
 *      ids that 0.1.3 and older remembered too early are used only if the user agrees.
 *   5. FAIL LOUDLY: zero links or zero conversation containers throws a clear
 *      error instead of producing empty/garbage output.
 *
 * CAVEAT: the selectors below are undocumented Gemini internals (valid as of
 * mid-2026) and WILL break when Google changes the UI. Always run the output
 * through the Python verifier (`gemini-export --verify`) before trusting it.
 * For guaranteed-complete history, Google Takeout (My Activity > Gemini Apps)
 * is the authoritative route.
 */

(function () {
  "use strict";

  const CONFIG = {
    // --- Selectors (undocumented; update here when Gemini's DOM changes) ---
    sidebarLink: 'a[href^="/app/"]',
    turnContainer: ".conversation-container",
    userQuery: ["user-query .query-text", "user-query", ".query-text"],
    modelResponse: [
      "model-response .markdown",
      ".model-response-text",
      "model-response",
      "message-content",
    ],
    // --- Sidebar controls (the list only renders when the sidebar is expanded;
    //     a COLLAPSED sidebar has zero conversation anchors -> the #1 failure) ---
    openSidebarLabel: "Open sidebar", // button aria-label that expands the rail
    chatsSectionId: "chats-expandable-section",
    sectionToggle: '[data-test-id="expandable-section-toggle"]',
    scroller: "infinite-scroller", // virtualized list container to scroll
    // --- Timing ---
    pollIntervalMs: 600, // gap between stability reads
    perConversationTimeoutMs: 20000, // hard cap before we give up / fallback
    settleAfterNavMs: 400, // small grace after navigation starts
    listQuietRounds: 17, // the chat list is complete after 17 looks (10 s) without news
    // --- Safety ---
    dupRatioWarn: 0.05, // warn in console if duplicate bodies exceed this
    storageKey: "gce_saved_ids_v1",
    storageCheckedKey: "gce_saved_ids_checked", // set when 0.1.4 or newer wrote those ids
  };

  // No-break spaces Gemini emits (U+00A0, U+202F), built from char codes so
  // this source file stays pure ASCII. Normalized to plain spaces.
  const NBSP_RE = new RegExp("[" + String.fromCharCode(0xa0, 0x202f) + "]", "g");

  // ---------------------------------------------------------------- helpers

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function logInfo(...a) {
    console.log("%c[GCE]", "color:#4285F4;font-weight:bold", ...a);
  }
  function logWarn(...a) {
    console.warn("[GCE]", ...a);
  }

  async function sha256Hex(text) {
    const buf = await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(text)
    );
    return Array.from(new Uint8Array(buf))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  // Mirror of the Python clean_text(): strip a11y labels, normalize spaces. A label has
  // its own line (or a colon); "You said it yourself" is the user's own sentence. Spaces
  // at the start of a line stay: they are the indentation of code.
  function cleanText(text) {
    if (!text) return "";
    return text
      .replace(NBSP_RE, " ")
      .replace(/\r\n?/g, "\n")
      .replace(/^\s*(you said|gemini said)\s*(?:[:\n]\s*|$)/i, "")
      .split("\n")
      .map((l) => l.replace(/(\S)[ \t]+/g, "$1 ").replace(/\s+$/, ""))
      .join("\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  function firstMatchText(root, selectors) {
    for (const sel of selectors) {
      const el = root.querySelector(sel);
      if (el && el.innerText && el.innerText.trim()) return el.innerText;
    }
    return "";
  }

  function idFromHref(href) {
    const m = (href || "").match(/\/app\/([^/?#]+)/);
    return m ? m[1] : null;
  }

  function currentPathId() {
    return idFromHref(location.pathname);
  }

  // ----------------------------------------------------------- collect list

  // Snapshot the conversation anchors currently in the DOM.
  function collectConversations() {
    const seen = new Map();
    for (const a of document.querySelectorAll(CONFIG.sidebarLink)) {
      const id = idFromHref(a.getAttribute("href"));
      if (!id || seen.has(id)) continue;
      const title =
        (a.getAttribute("aria-label") || a.innerText || "").trim() ||
        `(untitled ${id})`;
      seen.set(id, { id, title, el: a });
    }
    return Array.from(seen.values());
  }

  // Load and harvest the COMPLETE conversation list.
  //
  // Two real-world gotchas, both confirmed live:
  //   * A COLLAPSED sidebar renders zero `a[href^="/app/"]` anchors (the #1
  //     "0 links found" failure) - so we open it first.
  //   * The list is LAZY-PAGINATED: only ~the first few hundred chats load
  //     initially; scrolling to the bottom fetches the next page. A single
  //     snapshot therefore misses the tail. So we repeatedly jump to the bottom
  //     and ACCUMULATE ids across scroll steps until the list has stopped growing
  //     for CONFIG.listQuietRounds - a slow page must not end the list early.
  async function harvestConversations(button) {
    // 1) Expand the sidebar rail if it is collapsed.
    if (document.querySelectorAll(CONFIG.sidebarLink).length === 0) {
      const openBtn = document.querySelector(
        `button[aria-label="${CONFIG.openSidebarLabel}"]`
      );
      if (openBtn) {
        openBtn.click();
        await sleep(1500);
      }
    }

    // 2) Ensure the "Recent" (chats) section is expanded.
    const section = document.querySelector(`[data-test-id="${CONFIG.chatsSectionId}"]`);
    if (section && !/\bexpanded\b/.test(section.className)) {
      const toggle = Array.from(
        document.querySelectorAll(CONFIG.sectionToggle)
      ).find((b) => /recent/i.test(b.getAttribute("aria-label") || ""));
      if (toggle) {
        toggle.click();
        await sleep(1000);
      }
    }

    // 3) Accumulate across scroll steps (handles pagination + virtualization).
    const merged = new Map();
    const absorb = () => {
      for (const c of collectConversations()) {
        if (!merged.has(c.id)) merged.set(c.id, c);
      }
    };
    absorb();

    const scroller = document.querySelector(CONFIG.scroller);
    if (scroller) {
      let lastSize = 0;
      let lastHeight = 0;
      // Counted in rounds, not by the clock, which jumps when the computer sleeps. And no
      // limit on the rounds: it would cut off a list of several thousand chats unnoticed.
      let quiet = 0;
      while (quiet < CONFIG.listQuietRounds) {
        scroller.scrollTop = scroller.scrollHeight;
        await sleep(600); // give a lazy page time to load before re-reading
        absorb();
        if (button) button.textContent = `GCE: loading list... ${merged.size}`;
        quiet += 1;
        // The height counts too: a page can take up room before its links are readable.
        if (merged.size > lastSize || scroller.scrollHeight > lastHeight) {
          lastSize = merged.size;
          lastHeight = Math.max(lastHeight, scroller.scrollHeight);
          quiet = 0;
        }
      }
      scroller.scrollTop = 0;
      await sleep(400);
      absorb();
    }

    return Array.from(merged.values());
  }

  // --------------------------------------------------------------- scraping

  function scrapeCurrent() {
    const containers = document.querySelectorAll(CONFIG.turnContainer);
    const turns = [];
    for (const c of containers) {
      const userText = cleanText(firstMatchText(c, CONFIG.userQuery));
      if (userText) turns.push({ role: "user", text: userText });
      const modelText = cleanText(firstMatchText(c, CONFIG.modelResponse));
      // Push a model turn even if empty (image-only) so structure is preserved.
      turns.push({ role: "model", text: modelText });
    }
    return { turns, containerCount: containers.length };
  }

  function firstUserPrompt(turns) {
    const t = turns.find((x) => x.role === "user" && x.text.trim());
    return t ? t.text.trim() : "";
  }

  // Can these be two readings of one chat, the earlier one not fully loaded? Then every
  // message that both have is the same text, or the beginning of it.
  function maybeSameChat(a, b) {
    return a.every(
      (t, i) => !b[i] || t.text.startsWith(b[i].text) || b[i].text.startsWith(t.text)
    );
  }

  // Re-open the sidebar if it has collapsed (which drops every conversation
  // anchor). This happens mid-run on long exports - e.g. a very large
  // conversation spikes memory and the SPA sheds the list - and without this the
  // loop falls back to URL navigation, which renders only the shell, so every
  // remaining chat times out. Cheap no-op when the sidebar is already open.
  async function ensureSidebarOpen() {
    if (document.querySelectorAll(CONFIG.sidebarLink).length > 0) return;
    const openBtn = document.querySelector(
      `button[aria-label="${CONFIG.openSidebarLabel}"]`
    );
    if (openBtn) {
      openBtn.click();
      await sleep(1200);
    }
  }

  // Defensive: if a target anchor is not in the DOM (virtualized out on narrow
  // windows), scroll the list from the top until it appears.
  async function scrollToFindAnchor(id) {
    const sel = `a[href="/app/${id}"]`;
    let a = document.querySelector(sel);
    if (a) return a;
    const scroller = document.querySelector(CONFIG.scroller);
    if (!scroller) return null;
    scroller.scrollTop = 0;
    await sleep(200);
    let deepest = 0;
    let atBottom = 0;
    while (atBottom < 25) {
      a = document.querySelector(sel);
      if (a) return a;
      scroller.scrollTop = Math.min(
        scroller.scrollTop + scroller.clientHeight * 0.8,
        scroller.scrollHeight
      );
      await sleep(200);
      if (scroller.scrollTop > deepest) {
        deepest = scroller.scrollTop;
        atBottom = 0;
        continue;
      }
      // At the bottom: give a lazy page that this scroll triggered 5 s to arrive. With no
      // chat list on screen at all (sidebar collapsed) there is nothing to wait for.
      atBottom += 1;
      if (!document.querySelector(CONFIG.sidebarLink)) break;
    }
    return document.querySelector(sel);
  }

  // Navigate to a conversation via SPA routing. A direct /app/{id} page load only
  // renders the shell (not the messages), so we MUST click a live sidebar anchor.
  // Returns null if no clickable anchor could be found (the caller then marks the
  // conversation failed instead of scraping a blank shell). Otherwise returns the turns
  // that were on screen before the click: a lagging page goes on showing them under the
  // new URL, so waitForRender() must not accept them. Empty if the target was open.
  async function navigateTo(conv) {
    await ensureSidebarOpen();
    let anchor = document.querySelector(`a[href="/app/${conv.id}"]`);
    if (!anchor) anchor = await scrollToFindAnchor(conv.id);
    if (!anchor) return null;
    const onScreen = currentPathId() === conv.id ? [] : scrapeCurrent().turns;
    anchor.click();
    await sleep(CONFIG.settleAfterNavMs);
    return onScreen;
  }

  /*
   * Wait until it is SAFE to scrape the target conversation. `stale` holds the turns of
   * other conversations the page may still be showing. Returns { ok, reason, stable }.
   * "ok=false" means we must not save this one.
   */
  async function waitForRender(targetId, stale) {
    const deadline = Date.now() + CONFIG.perConversationTimeoutMs;
    let lastSig = "";
    let stableHits = 0;

    while (Date.now() < deadline) {
      await sleep(CONFIG.pollIntervalMs);

      // (a) URL must point at the target conversation.
      if (currentPathId() !== targetId) continue;

      // (b) There must be rendered conversation containers.
      const scraped = scrapeCurrent();
      if (scraped.containerCount === 0) continue;

      const fp = firstUserPrompt(scraped.turns);

      // (c) The first prompt must exist AND differ from what the page showed
      //     before. This is the guard that kills the stale-stub bug.
      if (!fp || stale.some((s) => firstUserPrompt(s) === fp)) continue;

      // (d) Container COUNT and total text length must both be stable across two
      //     consecutive reads. Including the count means we never scrape while
      //     Gemini is mid-transition and stale containers from the previous
      //     conversation are still being cleaned up.
      const sig =
        scraped.containerCount +
        ":" +
        scraped.turns.reduce((n, t) => n + t.text.length, 0);
      if (sig === lastSig) {
        stableHits += 1;
        if (stableHits >= 1) return { ok: true, reason: "stable", stable: true };
      } else {
        stableHits = 0;
        lastSig = sig;
      }
    }

    // Timed out. Proceed only if identity is at least correct; flag for review. Several
    // chats can start with "hi": refusing them for that alone would fail them on every run.
    if (currentPathId() === targetId) {
      const { turns } = scrapeCurrent();
      const fp = firstUserPrompt(turns);
      if (fp && !stale.some((s) => firstUserPrompt(s) === fp && maybeSameChat(s, turns))) {
        return { ok: true, reason: "timeout-fallback", stable: false };
      }
    }
    return { ok: false, reason: "timeout-unverified", stable: false };
  }

  // ---------------------------------------------------------- output writer

  // Streams NDJSON to a single file when the File System Access API exists;
  // otherwise buffers and downloads once at the end (with a warning). Either way the
  // file is complete only after close(); discard() ends the run without a file.
  async function makeWriter(fileName) {
    if (window.showSaveFilePicker) {
      try {
        const handle = await window.showSaveFilePicker({
          suggestedName: fileName,
          types: [
            { description: "NDJSON", accept: { "application/x-ndjson": [".ndjson"] } },
          ],
        });
        const stream = await handle.createWritable();
        return {
          mode: "stream",
          write: (line) => stream.write(line),
          close: () => stream.close(),
          discard: () => stream.abort(),
        };
      } catch (e) {
        logWarn("File picker cancelled or unavailable, buffering instead:", e);
      }
    }
    const buf = [];
    return {
      mode: "buffer",
      write: (line) => {
        buf.push(line);
        return Promise.resolve();
      },
      close: () => {
        const blob = new Blob(buf, { type: "application/x-ndjson" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = fileName;
        a.click();
        // Not right away: a browser that opens the URL a moment later would find nothing.
        setTimeout(() => URL.revokeObjectURL(url), 60000);
        return Promise.resolve();
      },
      discard: () => Promise.resolve(),
    };
  }

  // -------------------------------------------------------------- resume io

  function loadSavedIds() {
    try {
      return new Set(JSON.parse(localStorage.getItem(CONFIG.storageKey) || "[]"));
    } catch {
      return new Set();
    }
  }
  function persistSavedIds(set) {
    try {
      localStorage.setItem(CONFIG.storageKey, JSON.stringify(Array.from(set)));
      localStorage.setItem(CONFIG.storageCheckedKey, "1");
    } catch (e) {
      logWarn("Could not persist resume state:", e);
    }
  }

  // ------------------------------------------------------------- main loop

  // The record of a chat without content. It makes `gemini-export --verify` fail.
  function failedLine(conv, reason) {
    return (
      JSON.stringify({
        id: conv.id,
        title: conv.title,
        turns: [],
        source: "scraper",
        flags: ["failed", reason],
      }) + "\n"
    );
  }

  async function runExport(button) {
    const savedIds = loadSavedIds();
    // The file comes first: the browser opens a save dialog only within a few seconds of
    // the click, and loading a long list takes longer. A run that skips saved chats gets
    // a name of its own, because picking an existing file in that dialog empties it.
    const stamp = new Date().toISOString().slice(0, 16).replace(/[-:]/g, "").replace("T", "-");
    const fileName = savedIds.size ? `gemini_chats_${stamp}.ndjson` : "gemini_chats.ndjson";
    const writer = await makeWriter(fileName);
    // Up to 0.1.3 a chat was remembered before its file was on disk. After an interrupted run
    // such chats are in no file, and only the user can know. Not asked before the save dialog,
    // because answering may take longer than the browser allows that dialog.
    if (savedIds.size && !localStorage.getItem(CONFIG.storageCheckedKey)) {
      const skip = confirm(
        `Version 0.1.3 or older noted ${savedIds.size} chats as saved. It did that even when a ` +
          "run was interrupted and no file was written.\n\n" +
          "OK = I have a file with these chats, skip them.\n" +
          "Cancel = export all chats again."
      );
      if (!skip) savedIds.clear();
    }

    const run = { todo: [], total: 0, written: [], skipped: 0, failed: 0 };
    let stopped = null;
    try {
      await captureAll(button, savedIds, writer, run);
    } catch (e) {
      if (run.written.length + run.failed === 0) {
        await writer.discard().catch(() => {});
        throw e;
      }
      stopped = e; // the file still gets everything that was captured before this
      logWarn("Stopped early:", e);
    }

    try {
      // Only after an early stop: without a record of the chats that were not reached, the
      // verifier would take the shortened file for a complete one.
      for (const conv of run.todo) {
        await writer.write(failedLine(conv, "not-reached"));
        run.failed += 1;
      }
      await writer.close();
    } catch (e) {
      throw stopped || e; // no file, so none of these chats is remembered as saved
    }
    const msg =
      (stopped ? `STOPPED EARLY (${stopped.message}). ` : "Done. ") +
      `${run.written.length} saved in this file, ${run.skipped} skipped (saved earlier), ` +
      `${run.failed} failed, of ${run.total} chats in the list (writer: ${writer.mode}). ` +
      "Run 'gemini-export --verify' on the file.";
    logInfo(msg);
    button.textContent = stopped ? "GCE: stopped early" : `GCE: done (${run.failed} fail)`;

    // Only chats that are on disk may be skipped next time.
    const rememberWritten = () => {
      for (const id of run.written) savedIds.add(id);
      persistSavedIds(savedIds);
    };
    if (writer.mode === "stream" || run.written.length === 0) {
      rememberWritten(); // close() has put the file in place
      alert(msg);
      return;
    }
    // The page cannot see whether a download arrived, so the user has to say. Chrome answers
    // "no" by itself, without showing the question, while another tab or window is in front.
    await sleep(1500); // let the browser show the download first
    while (!document.hasFocus()) await sleep(500);
    const arrived = confirm(
      `${msg}\n\nIs ${fileName} in your downloads?\n` +
        "OK = yes, skip these chats next time.\n" +
        "Cancel = no, export them again next time."
    );
    if (arrived) rememberWritten();
  }

  // Loads the chat list and writes every conversation that is not in savedIds. The counts
  // go into `run`, so that runExport() still has them when this throws halfway.
  async function captureAll(button, savedIds, writer, run) {
    button.textContent = "GCE: loading list...";
    const conversations = await harvestConversations(button);
    if (conversations.length === 0) {
      throw new Error(
        "No conversation links found. Open the LEFT SIDEBAR so your chat list is " +
          "visible, then click Export again - Gemini renders the list only when the " +
          "sidebar is expanded (a collapsed sidebar has zero conversation links). " +
          "If the sidebar IS open and this persists, the selector '" +
          CONFIG.sidebarLink +
          "' may need updating."
      );
    }
    logInfo(`Found ${conversations.length} conversations.`);
    run.total = conversations.length;
    run.todo = conversations.slice();

    const bodyHashes = new Map(); // hash -> count, for the live dup audit

    let done = 0;
    let prevTurns = []; // of the last saved conversation
    let prevBodyHash = "";

    for (const conv of conversations) {
      done += 1;
      if (savedIds.has(conv.id)) {
        run.todo.shift();
        run.skipped += 1;
        button.textContent = `GCE: ${done}/${conversations.length} (skip)`;
        continue;
      }

      const onScreen = await navigateTo(conv);
      const verdict = onScreen
        ? await waitForRender(conv.id, [prevTurns, onScreen])
        : { ok: false, reason: "no-anchor", stable: false };

      if (!verdict.ok) {
        logWarn(`FAILED #${done} ${conv.id} (${conv.title}): ${verdict.reason}`);
        await writer.write(failedLine(conv, verdict.reason));
        run.todo.shift();
        run.failed += 1;
        button.textContent = `GCE: ${done}/${conversations.length} (FAIL ${run.failed})`;
        continue;
      }

      let scraped = scrapeCurrent();
      let bodyText = scraped.turns
        .map((t) => `${t.role}: ${t.text.trim()}`)
        .join("\n")
        .trim();
      let bodyHash = await sha256Hex(bodyText);

      // POST-SCRAPE DUPLICATE GUARD: identical to the previous body? Retry once.
      if (bodyHash === prevBodyHash && bodyText) {
        logWarn(`Duplicate body for ${conv.id}; retrying once...`);
        await sleep(CONFIG.pollIntervalMs * 2);
        scraped = scrapeCurrent(); // what is saved below has to be what was checked here
        bodyText = scraped.turns
          .map((t) => `${t.role}: ${t.text.trim()}`)
          .join("\n")
          .trim();
        bodyHash = await sha256Hex(bodyText);
        if (bodyHash === prevBodyHash) {
          logWarn(`STILL duplicate for ${conv.id}; marking FAILED (not saving stub).`);
          await writer.write(failedLine(conv, "duplicate-body"));
          run.todo.shift();
          run.failed += 1;
          button.textContent = `GCE: ${done}/${conversations.length} (FAIL ${run.failed})`;
          continue;
        }
      }

      const flags = verdict.stable ? [] : ["needs-review"];
      await writer.write(
        JSON.stringify({
          id: conv.id,
          title: conv.title,
          turns: scraped.turns,
          source: "scraper",
          flags,
        }) + "\n"
      );

      bodyHashes.set(bodyHash, (bodyHashes.get(bodyHash) || 0) + 1);
      run.todo.shift();
      run.written.push(conv.id);
      if (firstUserPrompt(scraped.turns)) prevTurns = scraped.turns;
      prevBodyHash = bodyHash;

      // Live duplicate-ratio audit.
      const dupCount = Array.from(bodyHashes.values())
        .filter((n) => n > 1)
        .reduce((a, n) => a + n, 0);
      const ratio = dupCount / run.written.length;
      if (ratio > CONFIG.dupRatioWarn) {
        logWarn(
          `Duplicate-body ratio ${(ratio * 100).toFixed(1)}% - inspect output; ` +
            "the page may be lagging behind navigation."
        );
      }

      button.textContent = `GCE: ${done}/${conversations.length}`;
    }
  }

  // --------------------------------------------------------------------- UI

  function injectButton() {
    if (document.getElementById("gce-export-btn")) return;
    const btn = document.createElement("button");
    btn.id = "gce-export-btn";
    btn.textContent = "GCE: Export all";
    Object.assign(btn.style, {
      position: "fixed",
      bottom: "16px",
      right: "16px",
      zIndex: "99999",
      padding: "10px 14px",
      background: "#4285F4",
      color: "#fff",
      border: "none",
      borderRadius: "8px",
      fontSize: "13px",
      cursor: "pointer",
      boxShadow: "0 2px 8px rgba(0,0,0,.3)",
    });
    btn.addEventListener("click", async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        await runExport(btn);
      } catch (e) {
        logWarn(e);
        alert("Export failed: " + e.message);
        btn.textContent = "GCE: Export all";
      } finally {
        btn.disabled = false;
      }
    });
    document.body.appendChild(btn);
  }

  const ready = setInterval(() => {
    if (document.body) {
      clearInterval(ready);
      injectButton();
    }
  }, 1000);
})();
