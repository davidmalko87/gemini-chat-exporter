/*
 * Gemini Chat Exporter - console snippet (no userscript manager required).
 *
 * HOW TO USE:
 *   1. Open https://gemini.google.com/ and sign in.
 *   2. Open DevTools (F12) -> Console.
 *   3. Paste this whole file and press Enter.
 *   4. Keep the tab open; gemini_chats.ndjson downloads when it finishes.
 *   5. Verify the result:  gemini-export --verify gemini_chats.ndjson
 *
 * This is the compact sibling of gemini-chat-exporter.user.js and keeps the same
 * safety guarantees: it validates CONTENT IDENTITY before scraping (URL id +
 * first prompt must match the target and differ from what was on screen before)
 * and refuses to save a body identical to the previous one. It therefore cannot
 * reproduce the stale-stub corruption that silently broke the earlier exporter.
 *
 * CAVEAT: selectors are undocumented Gemini internals and may break. Always run
 * the output through the verifier; for guaranteed-complete history use Google
 * Takeout (My Activity > Gemini Apps).
 */

(async function () {
  "use strict";

  const SEL = {
    link: 'a[href^="/app/"]',
    container: ".conversation-container",
    user: ["user-query .query-text", "user-query", ".query-text"],
    model: ["model-response .markdown", ".model-response-text", "model-response"],
  };
  const POLL = 600;
  const TIMEOUT = 20000;
  const LIST_QUIET = 17; // the chat list is complete after 17 looks (10 s) without news
  const NBSP = new RegExp("[" + String.fromCharCode(0xa0, 0x202f) + "]", "g");

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const idOf = (h) => ((h || "").match(/\/app\/([^/?#]+)/) || [])[1] || null;
  const pathId = () => idOf(location.pathname);

  const clean = (t) =>
    !t
      ? ""
      : t
          .replace(NBSP, " ")
          .replace(/\r\n?/g, "\n")
          .replace(/^\s*(you said|gemini said)\s*(?:[:\n]\s*|$)/i, "")
          .split("\n")
          .map((l) => l.replace(/(\S)[ \t]+/g, "$1 ").replace(/\s+$/, ""))
          .join("\n")
          .replace(/\n{3,}/g, "\n\n")
          .trim();

  function pick(root, sels) {
    for (const s of sels) {
      const el = root.querySelector(s);
      if (el && el.innerText && el.innerText.trim()) return el.innerText;
    }
    return "";
  }

  function scrape() {
    const cs = document.querySelectorAll(SEL.container);
    const turns = [];
    for (const c of cs) {
      const u = clean(pick(c, SEL.user));
      if (u) turns.push({ role: "user", text: u });
      turns.push({ role: "model", text: clean(pick(c, SEL.model)) });
    }
    return { turns, n: cs.length };
  }
  const firstPrompt = (turns) =>
    ((turns.find((x) => x.role === "user" && x.text.trim()) || {}).text || "").trim();
  // Can these be two readings of one chat, the earlier one not fully loaded?
  const maybeSameChat = (a, b) =>
    a.every((t, i) => !b[i] || t.text.startsWith(b[i].text) || b[i].text.startsWith(t.text));

  async function sha(t) {
    const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(t));
    return Array.from(new Uint8Array(b))
      .map((x) => x.toString(16).padStart(2, "0"))
      .join("");
  }

  // stale: turns of other chats that a lagging page may still be showing.
  async function waitRender(id, stale) {
    const end = Date.now() + TIMEOUT;
    let lastSig = "";
    let stable = 0;
    while (Date.now() < end) {
      await sleep(POLL);
      if (pathId() !== id) continue;
      const s = scrape();
      if (!s.n) continue;
      const fp = firstPrompt(s.turns);
      if (!fp || stale.some((x) => firstPrompt(x) === fp)) continue;
      // Container count + text length must both be stable (never scrape mid-transition).
      const sig = s.n + ":" + s.turns.reduce((a, t) => a + t.text.length, 0);
      if (sig === lastSig) {
        if (++stable >= 1) return { ok: true, stable: true };
      } else {
        stable = 0;
        lastSig = sig;
      }
    }
    // Out of time. Several chats can start with "hi": then the rest of the text decides.
    if (pathId() === id) {
      const { turns } = scrape();
      const fp = firstPrompt(turns);
      if (fp && !stale.some((x) => firstPrompt(x) === fp && maybeSameChat(x, turns)))
        return { ok: true, stable: false };
    }
    return { ok: false, stable: false };
  }

  // --- load + harvest the FULL list ---
  // Collapsed sidebar = 0 links; the list is also LAZY-PAGINATED, so we jump to
  // the bottom repeatedly and accumulate ids until it has stopped growing.
  const linkCount = () => document.querySelectorAll(SEL.link).length;
  if (linkCount() === 0) {
    const openBtn = document.querySelector('button[aria-label="Open sidebar"]');
    if (openBtn) { openBtn.click(); await sleep(1500); }
  }
  const seen = new Map();
  const absorb = () => {
    for (const a of document.querySelectorAll(SEL.link)) {
      const id = idOf(a.getAttribute("href"));
      if (id && !seen.has(id))
        seen.set(id, { id, title: (a.getAttribute("aria-label") || a.innerText || "").trim() || id });
    }
  };
  absorb();
  const scroller = document.querySelector("infinite-scroller");
  if (scroller) {
    let lastSize = 0, lastHeight = 0, quiet = 0;
    while (quiet < LIST_QUIET) {
      scroller.scrollTop = scroller.scrollHeight;
      await sleep(600);
      absorb();
      console.log(`[GCE] loading list... ${seen.size}`);
      quiet++;
      if (seen.size > lastSize || scroller.scrollHeight > lastHeight) {
        lastSize = seen.size;
        lastHeight = Math.max(lastHeight, scroller.scrollHeight);
        quiet = 0;
      }
    }
    scroller.scrollTop = 0; await sleep(400); absorb();
  }
  const list = Array.from(seen.values());
  if (!list.length) {
    throw new Error(
      "No conversations found. Open the LEFT SIDEBAR so your chat list is visible, " +
        "then re-run - Gemini renders the list only when the sidebar is expanded " +
        "(a collapsed sidebar has zero conversation links)."
    );
  }
  console.log(`[GCE] ${list.length} conversations found.`);

  const out = [];
  let prevTurns = [];
  let prevHash = "";
  let failed = 0;
  for (let i = 0; i < list.length; i++) {
    const c = list[i];
    // Re-open the sidebar if it collapsed mid-run (drops all anchors), then click
    // a live anchor by id (a direct URL load only renders the shell).
    if (document.querySelectorAll(SEL.link).length === 0) {
      const o = document.querySelector('button[aria-label="Open sidebar"]');
      if (o) { o.click(); await sleep(1200); }
    }
    let anchor = document.querySelector(`a[href="/app/${c.id}"]`);
    // Looked up again: a sidebar that collapsed and reopened may be a new element.
    const scroller = document.querySelector("infinite-scroller");
    if (!anchor && scroller) {
      scroller.scrollTop = 0; await sleep(150);
      let deepest = 0, atBottom = 0;
      while (!anchor && atBottom < 28) {
        scroller.scrollTop = Math.min(scroller.scrollTop + scroller.clientHeight * 0.8, scroller.scrollHeight);
        await sleep(180);
        anchor = document.querySelector(`a[href="/app/${c.id}"]`);
        // At the bottom: give a lazy page about 5 s to arrive (none will if there is no list).
        atBottom = scroller.scrollTop > deepest ? 0 : atBottom + 1;
        deepest = Math.max(deepest, scroller.scrollTop);
        if (atBottom && linkCount() === 0) break;
      }
    }
    let v;
    if (anchor) {
      // A lagging page keeps showing this under the next URL (nothing to rule out if the
      // chat we want is already open).
      const onScreen = pathId() === c.id ? [] : scrape().turns;
      anchor.click();
      await sleep(400);
      v = await waitRender(c.id, [prevTurns, onScreen]);
    } else {
      v = { ok: false, stable: false };
    }
    if (!v.ok) {
      failed++;
      out.push(JSON.stringify({ id: c.id, title: c.title, turns: [], source: "scraper", flags: ["failed"] }));
      console.warn(`[GCE] ${i + 1}/${list.length} FAILED ${c.id}`);
      continue;
    }
    const s = scrape();
    const body = s.turns.map((t) => `${t.role}: ${t.text.trim()}`).join("\n").trim();
    const h = await sha(body);
    if (h === prevHash && body) {
      failed++;
      out.push(JSON.stringify({ id: c.id, title: c.title, turns: [], source: "scraper", flags: ["failed", "duplicate-body"] }));
      console.warn(`[GCE] ${i + 1}/${list.length} duplicate body, not saved: ${c.id}`);
      continue;
    }
    out.push(
      JSON.stringify({
        id: c.id,
        title: c.title,
        turns: s.turns,
        source: "scraper",
        flags: v.stable ? [] : ["needs-review"],
      })
    );
    if (firstPrompt(s.turns)) prevTurns = s.turns;
    prevHash = h;
    console.log(`[GCE] ${i + 1}/${list.length} ${c.id}`);
  }

  const blob = new Blob([out.join("\n") + "\n"], { type: "application/x-ndjson" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "gemini_chats.ndjson";
  a.click();
  console.log(`[GCE] Done. ${out.length - failed} saved, ${failed} failed. Verify with: gemini-export --verify gemini_chats.ndjson`);
})();
