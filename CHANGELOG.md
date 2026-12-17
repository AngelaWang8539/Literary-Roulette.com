# Changelog

## 1.8 - one name, a clean tree, and thanks to Project Gutenberg
- **Renamed everywhere.** Settings start with `FW_` (they were `LR_`; an old one is ignored and the app logs a warning naming it), the admin header is `X-FW-Admin`, loggers are `folio_wanderer.*`, the
  User-Agent is `FolioWanderer/<version>`, the browser's saved-history database and exported-history marker are `folio-wanderer` (a history file exported before the rename still imports),
  `static/js/roulette.js` is `pick.js`, `#view-roulette` is `#view-reading`. Entries below this one still use the old names, as they were at the time.
- **Cleaned up.** Removed the old patch files and backups, the empty prototype `passages.json` files, the unused preview catalogue, the old-brand share image and about 40 lines of unused code; `.gitignore`
  no longer repeats itself and keeps leftovers out; dependencies are held to the tested series; one `VERSION`; `docs/GUNICORN.md` now matches `gunicorn.conf.py`.
- **Safer defaults.** `FW_ALLOW_PENDING_RIGHTS` is off unless set; `tools/preflight.py` also fails on leftover patch files and old `LR_` settings.
- **Respect for Project Gutenberg.** New README and `NOTICE.md` (credits, licences, rules to keep), a Thanks section on the About page, a Support Project Gutenberg link in the footer, share-preview tags.
- `tests/test_brand.py` now also checks that no old name returns, that no leftover files return, and that the README lists exactly the settings the code reads.

## 1.7 - mirrors first, the main site last
- **A mismatch fixed:** every book carried the addresses of `dev.gutenberg.org` / `www.gutenberg.org`, and the fetch tried those FIRST, although the docs (and `tools/preflight.py`) said the worker never uses www.
  Downloads now start at the verified mirrors; the main site is a last resort only with `LR_ALLOW_WWW=1`.
- `source.MIRRORS`: the HTTPS entries of Gutenberg's mirror list (San Diego; Norfolk, Virginia x2), each with its file layout (`epub` / `tree`), single-digit books under `0/`. Mirrors listed only over plain HTTP are left out;
  `LR_MIRROR_BASES` can add more (`epub:` prefix for the generated layout).
- Faster and more resilient: the fastest healthy mirror first (speed learned per host), a failing host skipped for the rest of a book, a 120 s budget per book, and the mirror-down state now covers every verified host.
- `tools/check_mirrors.py` tests each mirror address live from the machine you run it on. Tests: `tests/test_mirrors.py`.

## 1.6.1 - the page's own top-ups no longer trigger "the librarian is very busy"
- After each passage the page quietly tops up its pouch with 3 more books. Those speculative picks counted as waiting work, so on a fresh server (empty shelf, Gutenberg's 2 s spacing)
  one reader's top-ups pushed the queue past `LR_MAX_COLD_WAIT`; the next pick was then shed to the ready shelf and shown with the "very busy" note.
- `/api/draw` now takes `ahead` for those top-ups. While the queue is longer than half of `max_cold_wait`, an `ahead` pick is only prepared quietly in the background (the library still grows)
  and nothing is shown in its place. A pick someone is waiting for is unchanged: admitted, or honestly served from the ready shelf and said so.
- Checked in a real browser on an empty server: the note appeared on 4 of 8 spins before, 0 of 8 after.

## 1.6 - Reveal is instant
- Each ticket (draw, poll, another passage) carries the book's `card` (title, author, links, popularity), built by the same `book_card()` the reveal route uses.
  The page keeps it unseen in memory, so Reveal shows it at once with no request, then sends `book_revealed` to `/api/event` in the background (same analytics row and
  reader-interest signal as before). `/api/book/reveal` remains the fallback for a page without a card, such as a reopened history entry.
- The title still appears nowhere on the page before the click; only the card names the book. The popularity badge is as of the draw (a ticket lives at most `LR_TICKET_TTL`, 2 h).

## 1.5.3 - Reveal no longer scans the whole catalogue
- `/api/book/reveal` ranked the book's popularity with two COUNT queries over every eligible book with a download count (~78,000 joined rows) on EVERY click,
  about 300 ms on a fast machine and much more on Render's free CPU. The sorted counts are now kept in memory (`registry._population`, 5 minutes) and a rank is a
  binary search; an expired list keeps serving while a fresh one is built in the background. The whole request is now a few milliseconds of server work.

## 1.5.2 - starter books cleared
- The 40 English and 13 Chinese starter books were still `pending_verification`; all are Project Gutenberg editions (public domain in the USA), the same basis as the rest
  of the catalogue and the French starters, so they are now `public_domain_candidate`. A strict launch (`LR_ALLOW_PENDING_RIGHTS=0`) keeps all of them, and a test guards it.

## 1.5.1 - Render: pages answering 500 "unknown encoding: idna", and a locked registry
- `runtime.ensure_idna_codec()` loads the hostname codec once, at start, before any thread. Werkzeug encodes the Host of every request with it and Python keeps a
  failed codec lookup for the whole process, so one failed import made every page 500 until restart. If the import fails, the real reason is logged and an ASCII-only
  stand-in keeps the site up.
- A book that is already live is no longer reported as a failed preparation when the registry is locked by a long catalogue sync (`prep._mark_verified`); an unmarked book is still eligible.

## 1.5 - reliability: rolling 30-book waves, readers first, honest fallback
- **Root cause of the Render "fetch new book" failures:** library-growing jobs were counted as reader waiting time, so a wave of background books made every
  new pick look "busy" and shed it to a ready shelf that is empty on a fresh deploy, ending in a 503. Waiting time and `LR_QUEUE_CAP` now count reader jobs only
  (`jobstate.pending_cold("reader")`); background jobs have their own bound `LR_BACKGROUND_CAP`. A reader who picks a book that is already queued in the
  background promotes it, and the shared job store is updated so every process sees it.
- **Rolling waves:** per language, `LR_WAVE_SIZE` (30) distinct random books, skipping prepared, queued, failed-for-good and ineligible ones, at background priority;
  each book goes live the moment it is stored. Stock counts only books a reader may be served, so withdrawn books trigger a refill. Replaces `LR_FIRST_WAVE` / `LR_MAX_WAVE`.
- **Rights are checked again right before a book is published.**
- **Fallback:** the ready shelf is ordered by the reader's own history (unseen first, then the longest-ago). The reply says why (`fallback.reason`, per-ticket `fallback_reason`)
  and when repeats are shown (`fallback.repeats`). With nothing to serve, `/api/draw` answers 200 `{ok:false, code:"busy"}` (and `empty_shelf` is 200 too) instead of 503.
- **Page:** one reading action at a time (`static/js/actiongate.js`): all controls are really disabled while one runs and freed however it ends; answers that arrive after a
  history entry was opened are dropped; "busy" is shown as a note, not "Problem:".
- Tests: `tests/test_reliability.py` (en/fr/zh) and `tests/js/gate_tests.mjs`; tests that encoded the old behaviour were updated.

## 1.4 - first open, hide/reveal behaviour, fr/zh badges
- **First open is no longer stuck at 33%.** Library-growing jobs now yield to a reader: they wait while any reader's pick is queued or running, and only `LR_BACKGROUND_SLOTS` (default 1) run at once. A pick that is waiting for the courtesy gap shows as waiting, not as "fetching".
- **Hide keeps your place** (the button no longer scrolls the page back up). **Phone:** revealed details open below the reading area, as on the computer (they were ordered above it). The short excerpt and the empty row above the title are gone; Hide sits on the title row.
- **French / Chinese badges:** `LR_GUTENDEX_CENSUS=fr,zh` observes every French and Chinese book (minutes, not hours) so their percentile badges can appear. Author books no longer count against a language being "complete".
- `tools/loadtest.py` prints progress and warms up without artificial delays.


## 1.3 - book card, phone first screen (includes 1.2)

- Book card rebuilt to show only what helps: status badges + "Hide" on the top row; title; "By First Last" with years and illustrator as a small muted line; up to 3 tinted tags without the "Category:" prefix; a pull-quote from the passage just read; one primary "Read online" button and three quiet ghost buttons (Save, Share, Copy link); the "Had you heard of this book?" poll as a warm band with a thank-you after the answer.
- New `static/js/bookcard.js` (names, tags, pull-quote; pure functions with tests). The card is styled once, in the last block of `static/style.css`; `mobile.css` only adds phone tweaks. About 34 old card rules were removed.
- Phone first screen (patch 1.2): 56px header, 45px language bar, 13px intro, reading card about 60% of the screen, compact tray, notices moved under the tray, small footer.

## 1.0 - phone reading layout (computer look unchanged)

- New `static/mobile.css`, loaded only on screens up to 700px wide (`media` attribute in `base.html`): Lora/Poppins fonts, dark header with a rounded reading sheet, compact language pill, icon tray for the three actions, clean book card. `static/style.css` (the computer look) is untouched apart from the cover leftovers.
- Cover pictures removed everywhere (template, `app.js`, `library.py`, `runtime.py`, CSS).
- Popularity badge shortened ("Top 1%", "Top 10 this month", "Last 10%", "Discovery") by `static/js/badge.js` from the same data; full sentence in the tooltip. Share card uses the longer wording.

## 0.10 - one badge, one share card

- Badge: every tier has its own tone and mark, several wordings (a book always keeps its line), a real rank and download fact for the quiet tiers, and a "New to you" chip from this device's recent history. Books outside Gutenberg's monthly top 100 now use the catalogue's own download percentile instead of one repeated line.
- Share card: the new wide (computer) and tall (phone) designs replace the old card inside `static/js/sharecard.js`; fonts load only when a card is made. Demo books are labelled "Sample card". Still drawn on the visitor's device.
- Tests updated (share card) and added (badge lines).


## 0.9.0 - Book Registry, hardened providers, truthful popularity
- **Book Registry** (`registry.py`, SQLite): one stable `book_id` per book; rights, text and pool status are separate; provider snapshots; popularity observations; provider runs. The random index (`universe.py`, now schema 4) is built from it, so paused / withdrawn / failed books are never drawn (immediately, without a rebuild). The shipped index is upgraded locally, no network.
- **Registry Center** (`/admin/registry`, `LR_ADMIN_TOKEN`): Books, Imports, Sources & Sync. CLI twin: `tools/registry_admin.py`.
- **Author TXT intake** (`intake.py`): strict UTF-8, length and passage checks, duplicate hash, private hash-named store; a file that passes is only PENDING until rights are approved (territory, commercial scope, attribution, expiry) and the book is activated.
- **fetchguard.py**: https + host allowlist (redirects re-checked), User-Agent with contact (`LR_CONTACT_EMAIL`), timeouts, size and content-type limits, Retry-After, back-off with jitter, per-provider circuit breaker, shared rate gate. Catalogue download verifies the whole gzip, caps size, and a damaged / shrunken / duplicate-heavy file is REJECTED while the last good data stays live; an unchanged file rebuilds nothing.
- **Gutendex** enrichment (`gutendex.py`): targeted batches of 32 ids, dated snapshots, NULL for unknown counts, copyright flag holds a book for review, optional census.
- **Popularity is truthful**: the old placeholder percentile is gone. Percentile badges need a COMPLETE, fresh per-language population; a book outside the top 100 gets a neutral "off the beaten shelf" (it was labelled a hidden gem). Every badge names its source and period; Gutendex counts are not called "30-day" figures.
- **Draw**: the original cold pick stays a pending handle; overload or paused downloads fall back to the ready shelf and SAY so; the queue is bounded atomically; a new round starts only when every eligible book has been seen.
- **History**: 70 entries, language recorded, recent books seeded into the pouch BEFORE the first draw and kept when the catalogue reopens; export / restore file (not a sync).
- Production warns when `LR_SECRET_KEY` is not set. Constant-time admin token check, admin rate bucket. `tools/loadtest.py` for the concurrency gates.

## 0.8.0 - one catalogue source, honest first run
- Catalogue now comes from `pg_catalog.csv.gz`, the same single file the desktop app uses (seconds, not minutes). First run opens the catalogue
  with the librarian's cart and REAL progress; a prebuilt `data/universe_seed.sqlite` or `LR_CATALOG_CSV` makes it instant. Daily background refresh.
- Starter books are an emergency only (catalogue could not be opened, or all queues overloaded), never the default.
- Every spin is a uniform draw from the whole catalogue; prepared books are kept (the library grows toward the whole catalogue); cold picks show the
  librarian at once with real stages; overload swaps cold picks for random prepared books.
- Fixed the false "browser is blocking local storage" banner: an older IndexedDB missing a store is now repaired in place; the banner states the real reason.
- Removed the RDF snapshot pipeline, the rotating lake and the idle logic.

## 0.7.0
- Universe, lake, waves, minimalist look, 75-entry history cap, librarian drawing.

## 0.6.0
- Ready shelf, background worker, sealed ticket batches.
