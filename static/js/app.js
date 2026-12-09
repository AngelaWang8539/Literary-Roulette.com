// Page logic. Public-catalogue passages come from the server; history, saved books and
// uploaded books live only in this browser (see storage.js).
import { createLibrary, idbAdapter, memoryAdapter } from "./storage.js";
import { readEbook, UploadError } from "./ebook.js";
import { splitPassages } from "./chunker.js";
import * as roulette from "./roulette.js";
import * as Librarian from "./librarian.js";
import { createTicketPouch } from "./tickets.js";
import { createActionGate } from "./actiongate.js";
import { badgeText } from "./badge.js";
import { formatAuthor, cleanGenres } from "./bookcard.js";
import {cardBlob, shareOrDownload, describeShare, shareLink} from "./sharecard.js";

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const reduceMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

const ui = {
  text: $("passage-text"), note: $("passage-note"), start: $("start"), status: $("status"),
  another: $("btn-another"), reveal: $("btn-reveal"), spin: $("btn-spin"), hide: $("btn-hide"), save: $("btn-save"),
  revealLabel: $("reveal-label"), revealSub: $("reveal-sub"), details: $("book-details"),
  demo: $("demo-notice"), title: $("book-title"), author: $("book-author"), popularity: $("book-popularity"), genres: $("book-genres"), desc: $("book-description"),
  byline: $("book-byline"), saveLabel: $("save-label"), awThanks: $("aw-thanks"),
  pub: $("book-publication"), source: $("book-source"), links: $("book-links"), noLinks: $("no-links"),
  credit: $("credit"), contentNote: $("content-note"), awareness: $("awareness"), banner: $("mode-banner"),
};
const buttons = { start: ui.start, another: ui.another, reveal: ui.reveal, spin: ui.spin };
const counts = { passages: 0, books: 0, links: 0 };
const gate = createActionGate();
let panelOn = true;                      // false only while there is nothing to read (empty shelf)
const LANGUAGE = document.body.dataset.language || "en";

// What is on screen right now.
const S = { source: "catalogue", token: null, bookKey: null, passageKey: null, book: null, detailsOpen: false,
  up: { books: [], seenP: new Map(), seenB: new Set(), cur: null, revealed: null } };

// ---------- local library (IndexedDB, or memory if the browser blocks it) ----------
let lib = null;
const ready = (async () => {
  try {
    if (!globalThis.indexedDB) throw new Error("IndexedDB unavailable");
    const adapter = idbAdapter();
    await adapter.getAll("history");
    lib = createLibrary(adapter);
  } catch (err) {
    console.warn("Literary Roulette: local storage is unavailable:", err);
    lib = createLibrary(memoryAdapter());
    const reason = $("storage-reason");
    if (reason) reason.textContent = " (" + ((err && (err.name || err.message)) || "unknown reason") + ")";
    $("storage-warning").hidden = false;
  }
})();

// ---------- small helpers ----------
function setStatus(message, kind) {
  ui.status.textContent = (kind === "error" ? "Problem: " : "") + message;
  ui.status.className = "status" + (kind ? " " + kind : "");
}
function updateCounts() { $("count-passages").textContent = counts.passages; $("count-books").textContent = counts.books; $("count-links").textContent = counts.links; }
// The three actions (and the start button) are really disabled while any one of them runs, and only then.
function syncControls() {
  const running = gate.busy;
  [ui.another, ui.reveal, ui.spin].forEach((b) => { b.disabled = !panelOn || running; });
  ui.start.disabled = running;
}
function setPanelEnabled(on) { panelOn = on; syncControls(); }
const slowTimers = {};
function lock(name, on) {
  const b = buttons[name];
  b.setAttribute("aria-disabled", on ? "true" : "false"); b.classList.toggle("is-busy", on);
  clearTimeout(slowTimers[name]);
  if (on) slowTimers[name] = setTimeout(() => b.classList.add("is-slow"), 1000); else b.classList.remove("is-slow");   // "(loading)" only if it really is slow
  syncControls();
}
async function api(path, body) {
  try {
    const res = await fetch(path, { method: body === undefined ? "GET" : "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
    return await res.json();
  } catch { return { ok: false, code: "network", message: "Could not reach the site. Check your connection and try again." }; }
}

function logEvent(event, extra = {}) {
  // Fire and forget: analytics must never slow a click or surface an error to the reader.
  try {
    fetch("/api/event", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event, language: LANGUAGE, book_token: S.bookKey, ticket: S.ticket || undefined, ...extra }) }).catch(() => {});
  } catch { /* ignore */ }
}
const pouch = createTicketPouch({ api, language: LANGUAGE });

// Run one server action. Only one runs at a time: its buttons are disabled until it ends, however it ends.
// The librarian drawing appears only if the task is still running after one second.
async function act(name, mode, message, task, onOk) {
  const handle = gate.begin(name);
  if (!handle) return;
  const focused = document.activeElement;
  lock(name, true);
  setStatus("Loading\u2026");
  const op = Librarian.begin(mode, message);
  let data;
  try { data = await task(op); } catch { data = { ok: false, code: "network", message: "Could not reach the site. Check your connection and try again." }; }
  handle.finish(); lock(name, false);                                  // every loading state is cleared first, whatever happened
  if (focused && focused !== document.body && document.activeElement === document.body) focused.focus({ preventScroll: true });
  if (handle.stale) { op.done(); return; }                              // a newer view took over: never show an old answer
  if (!data.ok) {
    const soft = ["no_other_passage", "only_one_book", "busy"].includes(data.code);   // "busy": nothing wrong with the page, the reader's passage stays
    const message_ = data.message || "Something went wrong. Please try again.";
    soft ? op.done() : op.fail(message_);
    setStatus(message_, soft ? "note" : "error");
    if (data.code === "empty_shelf") { ui.text.textContent = message_; setPanelEnabled(false); ui.start.hidden = false; }
    if (data.code === "unknown_book") ui.start.hidden = false; // keep the text readable, offer a fresh spin
    return;
  }
  op.done();
  try { onOk(data); } catch (err) { console.error("Literary Roulette:", err); setStatus("Something went wrong while showing that. Please try again.", "error"); }
}

// The wait that ends in a real surprise: a uniform random pick from the whole catalogue. Stage names, the draw
// number and the percentage all come from the server (or the real steps of this page), never from a timer.
const fmt = (n) => Number(n || 0).toLocaleString(document.documentElement.lang || undefined);
const STAGE_MODE = { queued: "catalogue", fetching: "load", cleaning: "import", indexing: "import" };
async function drawWhenReady(op) {
  await oceanReady;
  let announced = false;
  const res = await pouch.next({
    // First run: the catalogue is being opened. The wait is certain, so the cart appears at once with REAL progress.
    onOpening: (progress) => {
      op.show();
      op.update(progress.message || "Opening the catalogue\u2026", { mode: "catalogue", percent: typeof progress.percent === "number" ? progress.percent : undefined });
    },
    // A cold book is being prepared: the wait is certain too. Stage names and percentages come from the server.
    onProgress: (p) => {
      if (!p) return;
      op.show();
      const mode = STAGE_MODE[p.stage] || "load";
      const indeterminate = p.percent === null || p.percent === undefined;
      const percent = indeterminate ? undefined : (p.stage === "queued" ? 25 : Math.min(95, 25 + Math.round(p.percent * 0.7)));
      const text = p.stage === "queued"
        ? (p.ahead > 0 ? `Waiting for a free librarian \u00b7 ${p.ahead} ahead` : `Drawing number ${fmt(p.drawNumber)} of ${fmt(p.total)}`)
        : (p.message || "Fetching this edition");
      op.update(text, { mode, percent, indeterminate });
      announced = true;
    },
    onNotice: (text) => setStatus(text, "note"),
  });
  if (res.ok && res.ticket?.fallback) {
    const why = res.ticket.fallback_reason === "source_paused" ? "Project Gutenberg is resting" : "The librarian is very busy";
    setTimeout(() => setStatus(`${why}, so this passage comes from the ready shelf: a smaller sample of the catalogue. It is temporary.`, "note"), 0);
  }
  else if (res.ok && pouch.info.mode === "starter") setTimeout(() => setStatus("The catalogue could not be opened, so this is a book from the small starter shelf. The librarian keeps trying.", "note"), 0);
  return res;
}

// ---------- the ocean line: what is waiting, and how much of it you have met ----------
const ocean = { total: 0, mode: "ocean", catalogue: null, library: 0, met: new Set() };
let oceanReady = Promise.resolve();
function renderOcean() {
  const line = document.getElementById("ocean-line"); if (!line) return;
  if (ocean.mode === "opening") {
    line.textContent = "The librarian is opening the catalogue of Project Gutenberg\u2026";
  } else if (ocean.mode === "starter") {
    line.textContent = "The catalogue could not be opened right now, so a small starter shelf is open. The librarian will keep trying.";
  } else if (ocean.total) {
    line.textContent = `A library of ${fmt(ocean.total)} stories. One draw chooses the book; its name stays hidden.` + (ocean.met.size ? ` You have met ${fmt(ocean.met.size)}.` : "");
  }
  const warning = document.getElementById("catalogue-warning");
  if (warning) {
  const failed = ocean.catalogue?.state === "failed";
  warning.hidden = !failed;
  warning.textContent = failed
    ? "Project Gutenberg's catalogue could not be refreshed. We're using a saved catalogue snapshot. While new books are being prepared, some quick spins may come from our local starter shelf. The librarian will keep retrying."
    : "";
  }
}
async function loadOcean() {
  try {
    const r = await (await fetch(`/api/ocean?language=${encodeURIComponent(LANGUAGE)}`)).json();
    if (r.ok) { ocean.total = r.total; ocean.mode = r.mode; ocean.catalogue = r.catalogue || null; ocean.library = r.library || 0; pouch.info.total = r.total; renderOcean(); }
    if (r.ok && r.mode !== "ocean") {
      setTimeout(loadOcean, 2000);
    } else if (r.ok && r.catalogue?.state === "failed") {
      setTimeout(loadOcean, 60000);
    }     // keep checking until the catalogue opens
  } catch { /* the ocean line is a nicety; reading never depends on it */ }
}

// ---------- showing a passage ----------
const fromApi = (d, book = null) => ({ source: "catalogue", token: d.token, ticket: d.ticket, bookKey: d.book_token, passageKey: d.token, text: d.text, notes: [], book, raw: d });

function showPassage(p, { record = true } = {}) {
  Object.assign(S, { source: p.source, token: p.token || null, ticket: p.ticket || null, bookKey: p.bookKey, passageKey: p.passageKey, card: p.raw?.card || null });   // the card stays unseen until Reveal
  ui.start.hidden = true;
  ui.text.textContent = p.text;
  ui.text.scrollTop = 0; ui.text.closest(".passage-scroll")?.scrollTo(0, 0);
  ui.note.textContent = (p.notes || []).join(". "); ui.note.hidden = !(p.notes && p.notes.length);
  ui.banner.hidden = p.source !== "upload";
  const radio = document.querySelector(`input[name=source][value=${p.source}]`); if (radio) radio.checked = true;
  setPanelEnabled(true);
  if (p.book) openDetails(p.book); else closeDetails(false);
  if (record) {
    counts.passages++; updateCounts();
    if (p.source === "catalogue" && p.raw) { pouch.shown(p.raw); logEvent("passage_displayed"); ocean.met.add(p.bookKey); renderOcean(); }
    ready.then(async () => {
      await lib.addHistory({ source: p.source, bookKey: p.bookKey, passageKey: p.passageKey, text: p.text, language: LANGUAGE });
      if (p.book) await lib.markBookRevealed(p.source, p.bookKey, p.book);
    }).catch(() => {});
  }
}

// ---------- book details ----------
const newMemo = new Map();           // book -> was it new to this reader? Asked once, so hide + reveal again keeps the answer
function markNewToYou(b) {
  const key = S.source + ":" + S.bookKey;
  if (!newMemo.has(key)) newMemo.set(key, ready.then(() => lib.wasRevealed(S.source, S.bookKey)).then((seen) => !seen).catch(() => false));
  newMemo.get(key).then((isNew) => {
    if (isNew && S.book === b && !ui.popularity.hidden && !ui.popularity.querySelector(".popularity-new")) ui.popularity.prepend(el("span", "popularity-new", "New to you"));
  });
}
const EXTERNAL = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M7 17L17 7M9 7h8v8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
function resetAwareness() { ui.awareness.classList.remove("answered"); ui.awThanks.hidden = true; ui.awThanks.textContent = ""; }
const THANKS = { known: "A familiar friend. Thanks for telling us.", unknown: "A fresh discovery. Thanks for telling us.", unsure: "Not sure is a fair answer. Thanks for telling us." };
function renderBook(b) {
  if (!ui.popularity) { ui.popularity = el("div", "popularity-badge"); ui.author.after(ui.popularity); } // self-heal an older template
  const who = formatAuthor(b.author);
  ui.title.textContent = b.title; ui.desc.textContent = b.description || "";
  ui.author.textContent = who.by ? "By " + who.by : ""; ui.author.hidden = !who.by;
  ui.byline.replaceChildren(...[who.years, ...who.roles].filter(Boolean).map((t) => el("span", "", t)));   // years, then "Illustrated by ..."; the dots are CSS
  ui.byline.hidden = !ui.byline.firstChild;
  ui.demo.hidden = !b.is_demo;
  ui.popularity.replaceChildren();
  ui.popularity.className = "popularity-badge";
  const badge = badgeText(b.popularity);
  if (badge) {
    const tier = ["jackpot", "lucky", "discovery", "hidden-gem"].includes(b.popularity.tier) ? b.popularity.tier : "discovery";
    ui.popularity.classList.add(`tier-${tier}`);
    ui.popularity.append(el("span", "popularity-pill", badge.short));
    ui.popularity.hidden = false;
    markNewToYou(b);
    // the full sentence lives in the tooltip and the screen-reader label, not on screen
    ui.popularity.title = b.popularity.note || "Based on Project Gutenberg's approximate downloads in the previous 30 days; this is popularity, not literary quality.";
    ui.popularity.setAttribute("aria-label", [b.popularity.label, b.popularity.detail].filter(Boolean).join(". "));
  } else {
    ui.popularity.hidden = true;
    ui.popularity.removeAttribute("title");
    ui.popularity.removeAttribute("aria-label");
  }
  ui.genres.replaceChildren(...cleanGenres(b.genres).slice(0, 3).map((g) => el("li", "", g)));
  ui.pub.textContent = b.publication || ""; ui.pub.hidden = !b.publication;
  const src = [b.source?.edition, b.source?.location].filter(Boolean).join(", ");
  ui.source.textContent = src ? "This passage: " + src + "." : ""; ui.source.hidden = !src;
  ui.links.replaceChildren(...(b.links || []).map((l, i) => {
    const li = el("li"), a = el("a", "cbtn " + (i === 0 ? "primary" : "ghost")); a.href = l.href; a.target = "_blank"; a.rel = "noopener noreferrer";
    a.append(el("span", "", l.label), el("span", "sr", "Opens in a new tab")); a.insertAdjacentHTML("beforeend", EXTERNAL); li.append(a); return li;
  }));
  ui.noLinks.hidden = (b.links || []).length > 0;
  ui.credit.replaceChildren();
  if (b.source_credit) {
    const a = el("a", "", b.source_credit.label); a.href = b.source_credit.url; a.target = "_blank"; a.rel = "noopener noreferrer";
    ui.credit.append(a, " \u2013 ", el("span", "", b.source_credit.note));
  }
  ui.credit.hidden = !b.source_credit;
  ui.contentNote.textContent = b.content_note ? "Content note: " + b.content_note : ""; ui.contentNote.hidden = !b.content_note;
}
async function refreshSaveButton() {
  await ready;
  const saved = S.book && (await lib.isSaved(S.source, S.bookKey));
  ui.saveLabel.textContent = saved ? "Saved" : "Save";
  ui.save.title = saved ? "Remove from saved" : "";
  ui.save.classList.toggle("on", !!saved);
  ui.save.setAttribute("aria-pressed", saved ? "true" : "false");
}
function openDetails(book) {
  S.book = book; renderBook(book);
  ui.details.hidden = false; S.detailsOpen = true;
  ui.reveal.setAttribute("aria-expanded", "true");
  ui.revealLabel.textContent = "Hide book details"; ui.revealSub.textContent = "Keep the passage, put the title away";
  refreshSaveButton();
}
function closeDetails(tellServer) {
  ui.details.hidden = true; S.detailsOpen = false; ui.awareness.hidden = true; resetAwareness();
  ui.reveal.setAttribute("aria-expanded", "false");
  ui.revealLabel.textContent = "Reveal this book"; ui.revealSub.textContent = "See the title, author and where to read it";
  if (tellServer && S.source === "catalogue" && S.bookKey) logEvent("book_hidden");
}
function afterReveal(book) {
  openDetails(book); counts.books++; updateCounts(); // show the book first; the counter follows
  ready.then(() => lib.markBookRevealed(S.source, S.bookKey, book)).catch(() => {});
  resetAwareness(); ui.awareness.hidden = S.source !== "catalogue";
  const shareBtn = $("btn-share"); if (shareBtn) shareBtn.hidden = S.source !== "catalogue";
  const copyBtn = $("btn-copy-link"); if (copyBtn) copyBtn.hidden = S.source !== "catalogue";
  setStatus("Book revealed. Your passage has not changed.");
  ui.details.focus({ preventScroll: true });
  ui.details.scrollIntoView({ block: "nearest", behavior: reduceMotion() ? "auto" : "smooth" });
}

// ---------- share the discovery: a picture made on this device ----------
$("btn-share")?.addEventListener("click", async () => {
  if (S.source !== "catalogue" || !S.book) return;
  const note = $("share-note"), btn = $("btn-share");
  btn.setAttribute("aria-disabled", "true");
  try {
    const pop = S.book.popularity, genres = (S.book.genres || []).slice(0, 2).join(" \u00b7 ");
    const blob = await cardBlob({ text: ui.text.textContent, title: S.book.title, author: formatAuthor(S.book.author).by || S.book.author,
      badge: badgeText(pop) ? { label: badgeText(pop).long, tier: pop.tier } : null,
      meta: [S.book.publication, genres].filter(Boolean), source: S.book.source && S.book.source.location,
      pill: S.book.is_demo ? "Sample card" : "" });
         const how = await shareOrDownload(blob, { title: S.book.title, text: `${S.book.title} \u2014 found on Literary Roulette`, url: shareLink(ui.text.textContent) });
    if (how !== "cancelled") logEvent("share_created");
        note.textContent = describeShare(how);
    note.hidden = !note.textContent;
  } catch { note.textContent = "Sorry, the card could not be made on this device."; note.hidden = false; }
  btn.removeAttribute("aria-disabled");
});
// ---------- copy the home page link (for X, WhatsApp, anywhere a picture and a link must travel separately) ----------
$("btn-copy-link")?.addEventListener("click", async () => {
  const note = $("share-note"), link = shareLink(ui.text.textContent);
  try { await navigator.clipboard.writeText(link); note.textContent = "Link copied. Paste it next to the picture."; }
  catch { note.textContent = "Copy this link: " + link; }
  note.hidden = false;
});
// ---------- uploaded books: the three actions, run locally ----------
const upBook = (id) => S.up.books.find((b) => b.id === id);
const seenSet = (id) => { if (!S.up.seenP.has(id)) S.up.seenP.set(id, new Set()); return S.up.seenP.get(id); };
async function loadUploads() { await ready; S.up.books = await lib.getAllUploads(); }
function upPayload(rec) {
  return { title: rec.title, author: rec.author || "Unknown author", genres: [], is_upload: true, links: [], publication: null,
    description: `Uploaded from your device (${rec.fileName}). Stored only in this browser.`, source: {} };
}
function showUp(bookId, index, extra = {}) {
  const rec = upBook(bookId);
  S.up.cur = { bookId, index }; seenSet(bookId).add(index);
  showPassage({ source: "upload", token: null, bookKey: bookId, passageKey: index, text: rec.passages[index], book: S.up.revealed === bookId ? upPayload(rec) : null, ...extra });
}
async function startUploads() {
  await loadUploads();
  if (!S.up.books.length) { setStatus("You have not uploaded any books yet.", "error"); return false; }
  S.up.seenP = new Map(); S.up.seenB = new Set(); S.up.revealed = null;
  const { bookId, index } = roulette.pickFirst(S.up.books);
  S.up.seenB.add(bookId); showUp(bookId, index);
  setStatus("Passage loaded from your uploaded books."); return true;
}
function anotherUp() {
  const { bookId, index } = S.up.cur, idx = roulette.pickOtherPassage(upBook(bookId), index, seenSet(bookId));
  if (idx === null) return setStatus("This book has only one passage, so there is no other to show. You can still reveal it or spin another book.", "note");
  showUp(bookId, idx); setStatus("New passage from the same book.");
}
function spinUp() {
  const pick = roulette.pickOtherBook(S.up.books, S.up.cur.bookId, S.up.seenB);
  if (!pick) return setStatus("You have only uploaded one book, so there is nothing else to spin to.", "note");
  if (pick.restarted) { S.up.seenB = new Set(); S.up.seenP = new Map(); }
  S.up.seenB.add(pick.bookId); S.up.revealed = null;
  showUp(pick.bookId, roulette.pickInBook(upBook(pick.bookId), seenSet(pick.bookId)));
  setStatus(pick.restarted ? "You have now met every uploaded book once. Starting a fresh round." : "A different book, hidden again. Read on.");
}

// ---------- the three actions ----------
const startCatalogue = () => { if (gate.busy) return; pouch.reset(); S.book = null; return act("start", "catalogue", "Opening the catalogue", drawWhenReady,
  (res) => { showPassage(fromApi(res.ticket)); setStatus("Your passage is ready. Choose any option."); }); };
function onAnother() {
  if (!S.bookKey) return;
  if (S.source === "upload") return anotherUp();
  logEvent("another_passage_requested");
  const keepBook = S.detailsOpen && S.book ? { ...S.book, source: { ...(S.book.source || {}), location: null } } : null;
  act("another", "load", "Finding another passage\u2026", () => pouch.another({ book_token: S.bookKey, ticket: S.ticket, token: S.token }),
    (d) => { showPassage(fromApi(d, keepBook)); setStatus("New passage from the same book." + (S.detailsOpen ? " Book details are still showing." : "")); });
}
function onSpin() {
  if (!S.bookKey) return;
  if (S.source === "upload") return spinUp();
  logEvent("another_book_requested");
  act("spin", "load", "Fetching another book\u2026", drawWhenReady,
    (res) => { showPassage(fromApi(res.ticket)); setStatus("A different book, hidden again. Read on."); });
}
async function doReveal() {
  if (!S.bookKey) return;
  if (S.source === "upload") { S.up.revealed = S.up.cur.bookId; return afterReveal(upPayload(upBook(S.up.cur.bookId))); }
  if (S.card) { afterReveal(S.card); logEvent("book_revealed"); return; }   // it travelled with the passage: nothing to wait for
  return act("reveal", "load", "Looking up the book\u2026",
    () => api("/api/book/reveal", { language: LANGUAGE, book_token: S.bookKey, ticket: S.ticket || undefined }), (d) => afterReveal(d.book));
}
function onReveal() {
  if (!S.bookKey) return;
  if (S.detailsOpen) { closeDetails(true); if (S.source === "upload") S.up.revealed = null; setStatus("Book details hidden. Your passage has not changed."); return; }
  doReveal();
}
ui.start.addEventListener("click", startCatalogue);
ui.another.addEventListener("click", onAnother);
ui.spin.addEventListener("click", onSpin);
ui.reveal.addEventListener("click", onReveal);
ui.hide.addEventListener("click", () => { onReveal(); ui.reveal.focus({ preventScroll: true }); });   // keep the reader where they are: the page just gets shorter
ui.links.addEventListener("click", (e) => { if (e.target.closest("a")) { counts.links++; updateCounts(); } });
ui.awareness.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-answer]"); if (!b || !S.bookKey) return;
  logEvent("awareness_" + b.dataset.answer);
  ui.awThanks.textContent = THANKS[b.dataset.answer] || THANKS.unsure; ui.awThanks.hidden = false;   // a thank-you inside the same banner; no invented statistics
  ui.awareness.classList.add("answered");
});
ui.save.addEventListener("click", async () => {
  if (!S.book) return;
  await ready;
  const id = lib.savedId(S.source, S.bookKey);
  if (await lib.isSaved(S.source, S.bookKey)) { await lib.removeSaved(id); setStatus("Removed from My Saved Books."); }
  else {
    const b = S.book;
    await lib.saveBook({ source: S.source, bookKey: S.bookKey, title: b.title, author: b.author, genres: b.genres || [], description: b.description || "",
      links: b.links || [], credit: b.source_credit || null, isUpload: !!b.is_upload, isDemo: !!b.is_demo, contentNote: b.content_note || null });
    if (S.source === "catalogue" && S.bookKey) logEvent("book_saved");
    setStatus("Saved to My Saved Books on this device.");
  }
  refreshSaveButton();
});

// ---------- My History ----------
const hist = { q: $("h-query"), f: $("h-filter"), list: $("h-list"), empty: $("h-empty"), count: $("h-count"), cache: new Map() };
const when = (ts) => new Date(ts).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
async function renderHistory() {
  await ready;
  const entries = await lib.listHistory({ query: hist.q.value, status: hist.f.value });
  hist.cache = new Map(entries.map((e) => [e.id, e]));
  hist.list.replaceChildren(...entries.map((e) => {
    const li = el("li", "card"); li.dataset.id = e.id;
    const preview = e.text.length > 200 ? e.text.slice(0, 200).replace(/\s+\S*$/, "") + "\u2026" : e.text;
    li.append(el("p", "preview", preview));
    const meta = el("p", "meta"); meta.append(el("span", "", when(e.ts) + ". "),
      el("strong", "", e.revealed ? `Book revealed: ${e.title}${e.author ? " by " + e.author : ""}` : "Book not revealed"));
    if (e.source === "upload") meta.append(el("span", "", " (your upload)"));
    const row = el("div", "row");
    for (const [act_, label] of [["open", "Open passage"], ["reveal", e.revealed ? "Show book details" : "Reveal this book"], ["remove", "Remove"]]) {
      const b = el("button", "btn quiet", label); b.type = "button"; b.dataset.act = act_; row.append(b);
    }
    li.append(meta, row); return li;
  }));
  hist.empty.hidden = entries.length > 0 || !!hist.q.value || hist.f.value !== "all";
  hist.count.textContent = entries.length ? `${entries.length} passage${entries.length === 1 ? "" : "s"} shown.` : (hist.empty.hidden ? "No passages match." : "");
}
async function openEntry(entry, reveal) {
  gate.invalidate();
  if (entry.source === "upload") {
    await loadUploads();
    const rec = upBook(entry.bookKey);
    if (!rec) return setStatus("That uploaded book has been removed.", "error");
    S.up.cur = { bookId: rec.id, index: Number(entry.passageKey) };
    S.up.revealed = null; S.up.seenB.add(rec.id);
    seenSet(rec.id).add(S.up.cur.index);
    showPassage({ source: "upload", token: null, bookKey: rec.id, passageKey: entry.passageKey, text: entry.text, book: null }, { record: false });
  } else {
    showPassage({ source: "catalogue", token: entry.passageKey, bookKey: entry.bookKey, passageKey: entry.passageKey, text: entry.text, book: null }, { record: false });
  }
  location.hash = ""; route();
  setStatus("Passage reopened from your history. Its book is still hidden unless you reveal it.");
  if (reveal) await doReveal();
}
hist.list.addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]"); if (!b) return;
  const entry = hist.cache.get(b.closest("li").dataset.id); if (!entry) return;
  if (b.dataset.act === "remove") { await lib.removeHistory(entry.id); renderHistory(); }
  else openEntry(entry, b.dataset.act === "reveal");
});
hist.q.addEventListener("input", renderHistory);
hist.f.addEventListener("change", renderHistory);
$("h-clear").addEventListener("click", async () => {
  await ready;
  if (confirm("Clear your whole reading history on this device? This cannot be undone.")) { await lib.clearHistory(); pouch.forget(); renderHistory(); }
});
$("h-export").addEventListener("click", async () => {
  await ready;
  const data = await lib.exportData();
  const url = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
  const link = Object.assign(document.createElement("a"), { href: url, download: `literary-roulette-history-${new Date().toISOString().slice(0, 10)}.json` });
  document.body.appendChild(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  setStatus("History exported. Keep the file somewhere safe: it is how you bring this history back on this or another device.");
});
$("h-import").addEventListener("change", async (e) => {
  const file = e.target.files && e.target.files[0]; e.target.value = "";
  if (!file) return;
  await ready;
  try {
    if (file.size > 5 * 1024 * 1024) throw new Error("That file is too large to be a history export.");
    const done = await lib.importData(JSON.parse(await file.text()));
    pouch.seed(await lib.recentBooks({ source: "catalogue", language: LANGUAGE }));
    renderHistory();
    setStatus(`Restored ${done.history} passage${done.history === 1 ? "" : "s"} and ${done.saved} saved book${done.saved === 1 ? "" : "s"}.`);
  } catch (err) { setStatus((err && err.message) || "That file could not be restored.", "error"); }
});

// ---------- My Saved Books ----------
async function renderSaved() {
  await ready;
  const items = await lib.listSaved();
  $("s-list").replaceChildren(...items.map((b) => {
    const li = el("li", "card"); li.dataset.id = b.id;
    li.append(el("h3", "", b.title), el("p", "author", "by " + b.author));
    if (b.genres?.length) li.append(el("ul", "chips", "")), li.lastChild.append(...b.genres.map((g) => el("li", "", g)));
    li.append(el("p", "description", b.description));
    if (b.contentNote) li.append(el("p", "meta", "Content note: " + b.contentNote));
    if (b.isUpload) li.append(el("p", "meta", "Your upload. Stored only in this browser."));
    if (b.links?.length) {
      const ul = el("ul", "links");
      for (const l of b.links) {
        const x = el("li"), a = el("a", "btn link");
        // Older saved catalogue links point at a passage token that may be gone; use the stable book token instead.
        a.href = b.source === "catalogue" && b.bookKey && l.kind ? `/go/${l.kind}/${b.bookKey}` : l.href;
        a.target = "_blank"; a.rel = "noopener noreferrer";
        a.append(el("span", "", l.label), el("span", "sub", "Opens in a new tab"));
        x.append(a); ul.append(x);
      }
      li.append(ul);
    }
    const rm = el("button", "btn quiet", "Remove from saved"); rm.type = "button"; rm.dataset.act = "remove"; li.append(rm);
    return li;
  }));
  $("s-empty").hidden = items.length > 0;
}
$("s-list").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act=remove]"); if (!b) return;
  await lib.removeSaved(b.closest("li").dataset.id); renderSaved(); refreshSaveButton();
});

// ---------- Upload my book ----------
const upStatus = (m, kind) => { $("u-status").textContent = (kind === "error" ? "Problem: " : "") + m; $("u-status").className = "status" + (kind ? " " + kind : ""); };
async function renderUploads() {
  await ready;
  const items = await lib.listUploads();
  $("u-list").replaceChildren(...items.map((u) => {
    const li = el("li", "card"); li.dataset.id = u.id;
    li.append(el("h3", "", u.title), el("p", "meta", `${u.author ? "by " + u.author + ". " : ""}File: ${u.fileName}. About ${u.passageCount} passages. ${Math.max(1, Math.round(u.size / 1024))} KB.`));
    const rm = el("button", "btn quiet", "Remove this book and its local data"); rm.type = "button"; rm.dataset.act = "remove"; li.append(rm);
    return li;
  }));
  $("u-empty").hidden = items.length > 0;
  $("u-radio-upload").disabled = items.length === 0;
}
$("u-file").addEventListener("change", async (e) => {
  const file = e.target.files[0]; if (!file) return;
  upStatus("Reading your book on this device\u2026");
  const op = Librarian.begin("import", "Indexing your book\u2026");
  await new Promise((r) => setTimeout(r, 30)); // let the message appear before the heavy work
  try {
    const book = await readEbook(file);
    const passages = splitPassages(book.text);
    if (passages.length < 3) throw new UploadError("empty", "Not enough readable story text was found in this file.");
    await ready;
    await lib.addUpload({ title: book.title, author: book.author, fileName: file.name, size: file.size, passages });
    upStatus(`Added \u201c${book.title}\u201d with about ${passages.length} passages. It is stored only in this browser.`);
    await renderUploads();
    op.done();
  } catch (err) {
    op.fail("That file could not be read.");
    upStatus(err instanceof UploadError ? err.message : "Something went wrong while reading this file. It may be damaged or too large for your browser.", "error");
  }
  e.target.value = "";
});
$("u-list").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act=remove]"); if (!b) return;
  const id = b.closest("li").dataset.id;
  if (!confirm("Remove this book and everything stored about it in this browser, including its history and saved entry?")) return;
  await lib.removeUpload(id);
  upStatus("Book removed from this browser.");
  const showing = S.source === "upload" && S.up.cur?.bookId === id;
  await renderUploads();
  if (showing) { S.up.cur = null; startCatalogue(); }
});
document.querySelectorAll("input[name=source]").forEach((r) => r.addEventListener("change", async () => {
  if (r.value === "upload") { if (await startUploads()) { location.hash = ""; route(); } else document.querySelector("input[name=source][value=catalogue]").checked = true; }
  else { await startCatalogue(); location.hash = ""; route(); }
}));

// ---------- views ----------
const VIEWS = { "": "view-roulette", "#history": "view-history", "#saved": "view-saved", "#upload": "view-upload" };
function route() {
  const h = location.hash in VIEWS ? location.hash : "";
  for (const id of Object.values(VIEWS)) $(id).hidden = id !== VIEWS[h];
  document.querySelectorAll(".main-nav a[data-view]").forEach((a) => (a.dataset.view === h ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  if (h === "#history") renderHistory(); else if (h === "#saved") renderSaved(); else if (h === "#upload") renderUploads();
  const heading = { "#history": "h-title", "#saved": "s-title", "#upload": "u-title" }[h];
  if (heading) $(heading).focus({ preventScroll: false });
}
addEventListener("hashchange", route);
route();
window.__lrReady = true;
(async () => {
  await ready;                                   // restore the books this reader met recently BEFORE the first draw, so none comes back
  try { pouch.seed(await lib.recentBooks({ source: "catalogue", language: LANGUAGE })); } catch { /* storage trouble: draw without history */ }
  oceanReady = loadOcean();
  startCatalogue();
})();