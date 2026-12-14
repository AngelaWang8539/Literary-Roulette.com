# Folio Wanderer

Read a passage from a random book, with the title hidden. Keep reading, find out which book it came from when you choose to, or spin to another one.
Every spin is a uniform random draw from tens of thousands of English, French and Chinese books, all of them from
[Project Gutenberg](https://www.gutenberg.org/).

## Built on Project Gutenberg

Folio Wanderer exists because of Project Gutenberg: a library made and kept alive by volunteers, and paid for by donations. This is how we try to be a good guest.

- **It is free and non-commercial.** No ads, no sales, no paid features, nothing that earns money from the books. We would rather send readers to Project Gutenberg than keep them here.
- **Every book points home.** When you reveal a book, its card links to that book's page on gutenberg.org, where the whole book, other formats and its licence are.
- **Please support them.** If a passage here made your day, [donate to Project Gutenberg](https://www.gutenberg.org/donate/). It is run by the Project Gutenberg Literary Archive Foundation, a charity.
- **We fetch gently.** Books are downloaded in the background from Gutenberg's own [official mirrors](https://www.gutenberg.org/help/mirroring.html), never from the main site unless you switch that on, at most two at a time with a pause between downloads, and each book is kept and shared so it is never fetched twice. The requests identify this site and its contact.
- **Rights.** Project Gutenberg books are public domain **in the United States**; laws differ elsewhere, so check your own country before reusing a text. Passages are short excerpts shown for reading; we do not offer the books for download.
- **No endorsement.** Folio Wanderer is an independent project, not affiliated with or endorsed by Project Gutenberg. "Project Gutenberg" is a registered trademark of the Project Gutenberg Literary Archive Foundation.

More credits (mirror hosts, fonts, libraries) and the rules to keep when changing the project are in [NOTICE.md](NOTICE.md).

## Run it on your computer (macOS / Linux)

```bash
cd folio-wanderer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. The first start copies the bundled catalogue snapshot and a few starter books, then refreshes the catalogue in the background.
To use a catalogue file you downloaded yourself: `FW_CATALOG_CSV="/path/to/pg_catalog.csv.gz" python app.py`.

Checks:

```bash
python -m unittest discover -s tests -t .      # the whole suite (it also runs the browser-logic tests when Node.js is installed)
sh tools/check_js.sh                           # syntax-check every browser script (needs Node.js)
python tools/preflight.py                      # is this folder and environment ready to launch?
python tools/check_mirrors.py                  # do Gutenberg's mirrors answer from this machine?
```

## Settings

Everything is configured with environment variables that start with `FW_`. All of them are optional.

| Variable | Default | Meaning |
|---|---|---|
| **Launch and safety** | | |
| `FW_PRODUCTION` | `0` | `1` for the public site: secure cookie, HTTPS-only header. |
| `FW_SECRET_KEY` | made once in `instance/` | Signs reading tickets. Set it on any host whose disk is wiped on restart, or every restart invalidates open sessions. |
| `FW_TRUSTED_PROXIES` | `0` | How many proxies sit in front (Render, Cloudflare, nginx): `1` for one. Needed for correct visitor addresses and HTTPS. |
| `FW_CSP` | `report` | `report`, `enforce` or `off`. Use `enforce` once the browser console shows no violations. |
| `FW_ADMIN_TOKEN` | unset | Turns on the registry admin pages and API (send it as `X-FW-Admin`). Unset means they answer 404. |
| `FW_ALLOW_PENDING_RIGHTS` | `0` | `1` also shows books whose rights are not cleared yet. Keep `0` in public. |
| `FW_RATE_API` / `FW_RATE_EVENT` / `FW_RATE_ADMIN` | `240` / `120` / `60` | Requests per minute per visitor (`0` = off). |
| **Reading** | | |
| `FW_BATCH_SIZE` | `3` | Books a page asks for at once. |
| `FW_TICKET_TTL` | `7200` | Seconds a reading ticket stays valid. |
| `FW_OFFLINE_STARTER` | `0` | `1` serves only the bundled starter books (no catalogue). |
| **Preparing books** | | |
| `FW_EMBEDDED_WORKER` | `1` | The web process also prepares books. Use `0` with a separate `python worker.py`. |
| `FW_LIBRARY_TARGET` | `100` | Prepared books to keep per language (`all` for everything). |
| `FW_WAVE_SIZE` | `30` | Random books chosen per language in one preparation wave. |
| `FW_BACKGROUND_CAP` | `120` | Most library-growing jobs allowed to wait. |
| `FW_BACKGROUND_SLOTS` | `1` | Library-growing jobs that may run at once. |
| `FW_QUEUE_CAP` | `40` | Most jobs a reader may be waiting on. |
| `FW_MAX_COLD_WAIT` | `12` | Seconds of queue after which a reader is served a prepared book instead (and told). |
| `FW_PREP_WORKERS` | `3` | Preparation threads. |
| `FW_PREP_CHECK_SECONDS` | `3` | How often the preparation scheduler looks. |
| `FW_REPLENISH` | `1` | `0` stops the library growing on its own. |
| **Gutenberg and mirrors** | | |
| `FW_SOURCE_MIN_INTERVAL` | `2.0` | Seconds between downloads, shared by every process. |
| `FW_SOURCE_CONCURRENCY` | `2` | Downloads at once. |
| `FW_MIRROR_BASES` | unset | Extra HTTPS mirrors (comma separated), tried after Gutenberg's own. A plain base is a digit-tree mirror; `epub:https://...` is the generated layout. |
| `FW_ALLOW_WWW` | `0` | `1` lets the main site (`www.gutenberg.org`) be the last resort after every mirror failed. |
| `FW_CONTACT_EMAIL` / `FW_SITE_URL` | unset | Put in the User-Agent so Gutenberg's operators can reach you. Set at least the email. |
| **Catalogue and popularity** | | |
| `FW_CATALOG_CSV` | unset | Use this catalogue file instead of downloading one. |
| `FW_CATALOGUE_MAX_AGE_HOURS` | `24` | How old the catalogue may get before it is refreshed. |
| `FW_GUTENDEX` | `1` | `0` turns off popularity (download counts). |
| `FW_GUTENDEX_CENSUS` | off | `all` or `fr,zh`: count every book of those languages so the "top N%" badge can appear. |
| `FW_GUTENDEX_HOURS` / `FW_GUTENDEX_PER_RUN` | `6` / `160` | How often and how much a popularity run does (`1/6` and `640` during a census). |
| **Server** | | |
| `FW_THREADS` | `8` | Threads per Gunicorn process. |

Settings from before the rename start with `LR_`. They are ignored, and the app logs a warning that names each one.

## What is where

| | |
|---|---|
| `app.py`, `hardening.py`, `runtime.py` | The web app, its safety layer (limits, headers), and the object that wires everything together. |
| `universe.py`, `registry.py`, `catalogue_sync.py`, `catalogue_csv.py` | The catalogue: which books exist, who may be shown, and the fast random index built from them. |
| `source.py`, `fetchguard.py`, `textproc.py`, `segment.py` | Getting a book: verified mirrors, polite downloads, decoding, cleaning, cutting into passages. |
| `prep.py`, `jobstate.py`, `shelf.py` | Preparing books in the background and the shared library of prepared books. |
| `draw.py`, `tickets.py`, `library.py` | Choosing what a reader sees, and the signed tickets that carry it. |
| `popularity.py`, `gutendex.py`, `analytics.py`, `stats.py` | Download-count popularity and the aggregate, anonymous usage counts. |
| `static/`, `templates/` | The pages, scripts and styles (no build step). |
| `docs/` | Architecture, registry and server notes. `CHANGELOG.md` is the history. |
