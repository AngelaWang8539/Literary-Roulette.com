"""Folio Wanderer web app: a random ocean of Project Gutenberg books, prepared once and shared by everyone.

Every spin is a uniform draw from the whole catalogue (universe.py, built from Gutenberg's pg_catalog.csv.gz). A book
that has been prepared before is instant; a cold one is fetched once by a background worker while the visitor watches
the librarian with real progress, then it stays in the shared library for every later reader. See README.md.
"""
import hmac
import os
import random
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, session

import analytics
import draw
import hardening
import popularity as popularity_mod
import tickets
from library import LINK_KINDS
from registry import RegistryError
from runtime import LANGUAGES, Runtime, warn_about_old_variables

SITE = {"creator_name": "Eka4806 @小红书, eka480659799 @X.com", "contact_email": "angie.374777@qq.com"}
EVENT_NAMES = ("passage_displayed", "another_passage_requested", "another_book_requested", "book_hidden",
               "book_saved", "book_revealed", "awareness_known", "awareness_unknown", "awareness_unsure", "share_created")
EVENT_INTEREST = {"passage_displayed": "displayed", "another_passage_requested": "another", "book_saved": "saved", "book_revealed": "reveal"}
MAX_SEEN_TOKENS = 300
STAGE_TEXT = {"queued": "Waiting in the queue", "fetching": "Fetching this edition", "cleaning": "Cleaning the text",
              "indexing": "Indexing passages", "ready": "Ready"}


def _env_flag(name, default):
    return os.environ.get(name, "1" if default else "0") == "1"


def create_app(test_config=None):
    warn_about_old_variables()
    base = Path(__file__).resolve().parent
    app = Flask(__name__)
    app.config.update(
        BASE_DIR=base, DATA_DIR=base / "data", INSTANCE_DIR=base / "instance", SHELF_DIR=None, DB_PATH=None,
        DEFAULT_LANGUAGE="en", RNG=None, SITE=SITE, 
        # Rights stay a separate gate from technical checks. While books.json still says
        # "pending_verification", this lets you test locally. Set FW_ALLOW_PENDING_RIGHTS=0 to go public.
        ALLOW_PENDING_RIGHTS=_env_flag("FW_ALLOW_PENDING_RIGHTS", False),
        EMBEDDED_WORKER=_env_flag("FW_EMBEDDED_WORKER", True),
        AUTO_REFRESH_CATALOGUE=True, CATALOGUE_MAX_AGE_HOURS=float(os.environ.get("FW_CATALOGUE_MAX_AGE_HOURS", "24")),
        TICKET_TTL=int(os.environ.get("FW_TICKET_TTL", "7200")),
        BATCH_SIZE=int(os.environ.get("FW_BATCH_SIZE", "3")), MAX_BATCH=5,
        CATALOG_CSV=None, OFFLINE_STARTER=_env_flag("FW_OFFLINE_STARTER", False),
        PREP_SETTINGS=None, FETCHER=None, ADMIN_TOKEN=os.environ.get("FW_ADMIN_TOKEN"),
    )
    if test_config:
        app.config.update(test_config)

    metrics = hardening.Metrics()
    rt = Runtime(app.config)
    app.runtime, app.catalogues, app.shelf = rt, rt.catalogues, rt.shelf
    app.secret_key = rt.secret
    secret_bytes = rt.secret.encode("utf-8")
    instance_dir = Path(app.config["INSTANCE_DIR"])
    db_path = app.config["DB_PATH"] or instance_dir / "analytics.db"
    for language, cat in rt.catalogues.items():
        app.logger.info("%s: %d books cleared; %d with verified local text; %d prepared and ready.",
                        language, len(cat.books), len(cat.local_texts), len(rt.starters(language)) + len(rt.lake(language)))
        for problem in cat.problems:
            app.logger.warning("%s catalogue: %s", language, problem)
    if app.config["ALLOW_PENDING_RIGHTS"]:
        app.logger.warning("Serving books whose rights_status is 'pending_verification' (FW_ALLOW_PENDING_RIGHTS=1). "
                           "Clear each book's rights before a public launch.")
    analytics.init_db(db_path)
    if not app.testing:
        analytics.start_writer(db_path)

    if not app.testing:
        # Threads that prepare books always run here, so a visitor's cold pick is never stranded. With
        # FW_EMBEDDED_WORKER=1 (default) this process also opens/refreshes the catalogue and grows the library;
        # with 0, run `python worker.py` once for that.
        rt.worker.seed_local()
        rt.worker.start(scheduler=app.config["EMBEDDED_WORKER"])
        if app.config["EMBEDDED_WORKER"] and app.config["AUTO_REFRESH_CATALOGUE"]:
            rt.sync.start()

    _next_meta_check = [0.0]
    _meta_lock = threading.Lock()

    @app.before_request
    def pick_up_changes_from_other_processes():
        if not request.path.startswith("/api/"):
            return
        if rt.shelf.refresh_if_changed():          # another process published or retired a book
            rt.sync_external()
        now = time.monotonic()
        if now >= _next_meta_check[0] and _meta_lock.acquire(blocking=False):
            try:
                _next_meta_check[0] = now + 10
                rt.universe.reload()               # also picks up Registry changes (paused / withdrawn books) made by another process
            finally:
                _meta_lock.release()

    def rng():
        return app.config["RNG"] or random

    def active_language():
        code = session.get("language", app.config["DEFAULT_LANGUAGE"])
        return code if code in LANGUAGES else "en"

    def body_json():
        body = request.get_json(silent=True)
        return body if isinstance(body, dict) else {}

    def language_from(body):
        code = body.get("language")
        return code if code in LANGUAGES else active_language()

    def fail(code, message, status=400, **extra):
        return jsonify(ok=False, code=code, message=message, **extra), status

    def clean_tokens(value, limit=MAX_SEEN_TOKENS):
        if not isinstance(value, list):
            return []
        return [v for v in value[:limit] if isinstance(v, str) and len(v) <= 40]

    def find_book(book_token, language=None):
        """(language, catalogue, book) from an opaque book token. A dictionary lookup, no file I/O."""
        order = [language] if language in rt.catalogues else []
        order += [code for code in rt.catalogues if code not in order]
        for code in order:
            book = rt.catalogues[code].book_by_token(book_token)
            if book and rt.shelf.has(code, book["id"]):
                return code, rt.catalogues[code], book
        return None

    def not_ready(language):
        # Nothing to serve is an expected state, not a server fault: a plain 200 the page can explain, never a bare 503.
        return fail("empty_shelf", f"No {LANGUAGES[language]} books are ready yet. The librarian is opening the catalogue; "
                    "try again in a moment, or run `python tools/prepare_shelf.py`.", 200, retry_after=5)

    def ocean_state(language):
        sync = rt.sync.status()
        return {"mode": rt.mode(language), "language": language, "total": rt.universe.count(language),
                "totals": {code: rt.universe.count(code) for code in LANGUAGES},
                "library": len(rt.lake(language)), "library_target": rt.worker.lake_target(language),
                "catalogue": {"state": sync.get("state"), "running": bool(sync.get("running")), "message": sync.get("message"),
                              "percent": sync.get("percent"), "error": sync.get("error")}}

    def book_card(language, cat, book, index):
        """The book's details: title, author, links and popularity. Metadata only, never the book text."""
        card = cat.book_payload(book, index)
        if str(book.get("gutenberg_id") or "").isdigit():       # popularity is read from the freshest complete data at the moment the card is built
            gid, reg_id, deep = int(book["gutenberg_id"]), f"pg-{language}-{int(book['gutenberg_id'])}", None
            rank = rt.registry.percentile(reg_id)                # only from a complete, fresh per-language population
            if rank:
                deep = popularity_mod.deep_payload(language, rank["rank"], rank["total"], rank["top_percent"], rank["value"],
                                                   rank["observed_at"], gid=gid)
            seen_count = None if deep else rt.registry.observed(reg_id)
            card["popularity"] = rt.popularity.payload(language, gid, deep=deep, observed=seen_count if seen_count and seen_count["status"] == "ok" else None)
        return card

    def make_ticket(language, cat, bid, index):
        text = rt.shelf.read_passage(language, bid, index)
        if text is None:
            return None
        book_token = cat.book_token(bid)
        book = cat.book_by_token(book_token)
        # The card travels with the passage so Reveal can be instant: the page keeps it unseen until the reader clicks.
        return {"ticket": tickets.issue(secret_bytes, language, book_token, index, app.config["TICKET_TTL"]),
                "token": cat.passage_key(bid, index), "book_token": book_token, "language": language, "text": text,
                "card": book_card(language, cat, book, index) if book else None}

    # ---- pages -------------------------------------------------------------------------------
    @app.get("/")
    def index():
        return render_template("index.html", site=app.config["SITE"], language=active_language())

    @app.get("/about")
    def about():
        return render_template("about.html", site=app.config["SITE"], language=active_language())

    @app.get("/healthz")
    def healthz():
        return jsonify(ok=True, ready=rt.ready_counts(), mode={code: rt.mode(code) for code in LANGUAGES})

    def admin_ok():
        token, sent = app.config["ADMIN_TOKEN"], request.headers.get("X-FW-Admin", "")
        return bool(token) and hmac.compare_digest(sent.encode("utf-8"), str(token).encode("utf-8"))

    # ---- status ------------------------------------------------------------------------------
    @app.get("/api/catalogue/status")
    def catalogue_refresh_status():
        return jsonify(rt.sync.status())

    @app.get("/api/shelf/status")
    def shelf_status():
        data = rt.worker.status(detail=admin_ok())
        data["ready"] = rt.ready_counts()
        data["mode"] = {code: rt.mode(code) for code in LANGUAGES}
        return jsonify(ok=True, **data)

    @app.get("/api/languages")
    def languages():
        return jsonify(ok=True, active=active_language(), languages=[
            {"code": code, "label": label, "ready_books": rt.universe.count(code) if rt.mode(code) == "ocean" else len(rt.starters(code))}
            for code, label in LANGUAGES.items()])

    @app.post("/api/language")
    def set_language():
        code = body_json().get("language")
        if code not in LANGUAGES:
            return fail("unknown_language", "Choose English, French or Chinese.")
        session["language"] = code
        return jsonify(ok=True, language=code, label=LANGUAGES[code], ready_books=rt.universe.count(code) if rt.mode(code) == "ocean" else len(rt.starters(code)))

    # ---- the read path -----------------------------------------------------------------------
    @app.get("/api/ocean")
    def ocean():
        language = request.args.get("language")
        return jsonify(ok=True, **ocean_state(language if language in LANGUAGES else active_language()))

    def random_ticket(language, cat, bid):
        total = rt.shelf.passage_count(language, bid)
        index = draw.pick_passage_index(total, lambda i: cat.passage_key(bid, i), set(), rng()) if total > 1 else (0 if total else None)
        return make_ticket(language, cat, bid, index) if index is not None else None

    @app.post("/api/draw")
    def draw_tickets():
        """A few sealed, anonymous tickets: different books, each a uniform draw from the whole eligible catalogue.

        A book prepared before comes back at once. A cold one is queued for the worker and returned as a `pending` handle to poll
        while the librarian works: the ORIGINAL random pick is kept. Only when the queue is longer than max_cold_wait, or downloads
        are paused after repeated failures, does a pick fall back to the ready shelf - and then the response says so
        (`fallback`), because the shelf is a sample of the catalogue, not the whole of it. A new round starts (`restarted`) only
        when the reader has seen every eligible book."""
        body = body_json()
        language = language_from(body)
        cat = rt.catalogues[language]
        try:
            count = int(body.get("count") or app.config["BATCH_SIZE"])
        except (TypeError, ValueError):
            count = app.config["BATCH_SIZE"]
        count = max(1, min(count, app.config["MAX_BATCH"]))
        ahead = bool(body.get("ahead"))                           # a quiet top-up of the pouch: nobody is waiting for these books yet
        seen_order = clean_tokens(body.get("seen"))               # this reader's own history, oldest first
        seen = set(seen_order)
        avoid = {b["id"] for t in clean_tokens(body.get("avoid"), 20) if (b := cat.book_by_token(t))}
        mode = rt.mode(language)
        if mode == "opening":
            sync = rt.sync.status()
            return fail("catalogue_opening", "The librarian is opening the catalogue.", 503, retry_after=1,
                        progress={"message": sync.get("message") or "Opening the catalogue\u2026", "percent": sync.get("percent")})
        out, pending, restarted, shed, why, repeats, skipped = [], [], False, 0, None, False, 0
        metrics.incr("draws")
        if mode == "starter":                    # the catalogue could not be opened: a small bundled shelf, said out loud
            ids = rt.starters(language)
            if not ids:
                return not_ready(language)
            picked, restarted = draw.pick_books(ids, cat.book_token, count, seen, rng(), avoid)
            out = [t for t in (random_ticket(language, cat, bid) for bid in picked) if t]
        else:
            total = rt.universe.count(language)
            unseen = lambda r: cat.book_token(r["id"]) in seen or r["id"] in avoid
            records = rt.universe.random_candidates(language, count, rng(), reject=unseen)
            if len(records) < count and total <= len(seen) + len(avoid) + len(rt.universe.ineligible):      # only a small catalogue can be used up
                if not any(not unseen(r) for r in rt.universe.iter_eligible(language)):
                    restarted = True                                                # everything seen: an explicit new round
                    records = rt.universe.random_candidates(language, count, rng(), reject=lambda r: r["id"] in avoid)
            for record in records:
                ready = rt.ready_book_id(language, record)
                if ready:
                    ticket = random_ticket(language, cat, ready)
                    if ticket:
                        out.append(ticket)
                        metrics.incr("ready_hits")
                    continue
                if ahead and (rt.worker.breaker_open() or rt.worker.estimated_wait() > rt.worker.settings.max_cold_wait / 2):
                    rt.worker.queue_in_background(language, record)       # a top-up never crowds out a pick someone waits for, and never shows
                    skipped += 1                                          # the ready shelf in its place: it is prepared quietly instead
                    continue
                admitted, reason = rt.worker.request_cold(language, record)
                if admitted:
                    pending.append({"handle": cat.book_token(record["id"]), "draw_number": record["draw_number"], "total": total})
                    metrics.incr("cold_pending")
                else:
                    shed, why = shed + 1, why or reason
                    rt.worker.queue_in_background(language, record)      # still prepare the original pick later: the library stays a fair sample
            if len(out) + len(pending) < count and not skipped:           # keep the reader's pouch stocked from the ready shelf
                taken = {t["book_token"] for t in out} | {p["handle"] for p in pending}
                # Shared stock is never used up by reading it: each reader's own history only orders the choice. Repeats are
                # allowed only in a real fallback (a fresh pick could not be prepared in time), and the reply says so.
                ready_pool = [bid for bid in rt.fallback_pool(language) if bid not in rt.universe.ineligible and cat.book_token(bid) not in taken]
                if shed:
                    backups, repeats = draw.pick_fallback(ready_pool, cat.book_token, count - len(out) - len(pending), seen_order, rng(), avoid)
                else:
                    backups, _ = draw.pick_books([b for b in ready_pool if cat.book_token(b) not in seen], cat.book_token, count - len(out) - len(pending), set(), rng(), avoid)
                served = [t for t in (random_ticket(language, cat, bid) for bid in backups) if t]
                if shed:
                    for t in served:
                        t["fallback"] = True                  # the reader's page can say this pick came from the ready shelf
                        t["fallback_reason"] = why
                    if served:
                        metrics.incr("fallback_served", len(served))
                out.extend(served)
        fallback = {"kind": "ready_shelf", "reason": why, "temporary": True} if shed and why and out else None
        if fallback and repeats:
            fallback["repeats"] = True                        # the reader has met every ready book: some are shown again, oldest first
        if restarted:
            metrics.incr("restarts")
        if not out and not pending and not skipped:
            if shed:                                          # genuine exhaustion: no fresh pick in time AND nothing ready to serve
                metrics.incr("exhausted")
                message = ("Project Gutenberg is resting and no prepared book is available yet. Your passage stays here; try again in a moment."
                           if why == "source_paused" else "The librarian is busy right now and no prepared book is available yet. Your passage stays here; try again in a moment.")
                return fail("busy", message, 200, retry_after=3, fallback={"kind": "exhausted", "reason": why, "temporary": True})
            return fail("only_one_book", "Only one usable book is available in this collection.", 200)
        return jsonify(ok=True, mode=mode, language=language, tickets=out, pending=pending, shed=shed, fallback=fallback,
                       restarted=restarted, total=rt.universe.count(language), ready_books=len(rt.lake(language)))

    @app.post("/api/draw/poll")
    def draw_poll():
        """Progress of picks that are still being prepared. Real stages, real numbers, from the shared job store, so
        it does not matter which web process answers."""
        body = body_json()
        language = language_from(body)
        cat = rt.catalogues[language]
        results = []
        for handle in clean_tokens(body.get("handles"), 8):
            book = cat.book_by_token(handle)
            view = None
            if not (book and rt.shelf.has(language, book["id"])):
                view = rt.worker.job_view(language, handle)
                if view and view["state"] == "done":          # published by another process a moment ago: pick it up
                    rt.sync_external()
                    book = cat.book_by_token(handle)
            if book and rt.shelf.has(language, book["id"]):
                ticket = random_ticket(language, cat, book["id"])
                results.append({"handle": handle, "state": "ready" if ticket else "failed", "percent": 100, "ticket": ticket})
            elif view and view["state"] in ("queued", "running"):
                message = STAGE_TEXT.get(view["stage"], "Working") + (f" \u00b7 {view['detail']}" if view["detail"] else "")
                results.append({"handle": handle, "state": "working", "stage": view["stage"], "percent": view["percent"],
                                "message": message, "ahead": view["ahead"] if view["stage"] == "queued" else 0,
                                "stalled": round(time.time() - view["moved"], 1)})
            else:
                results.append({"handle": handle, "state": "failed",
                                "message": "That edition could not be fetched, so the librarian is drawing another."})
        return jsonify(ok=True, results=results)

    @app.post("/api/passage/another")
    def another_passage():
        body = body_json()
        found = find_book(body.get("book_token"), body.get("language"))
        if not found:
            return fail("unknown_book", "That book is no longer on the shelf. Spin for a new one.")
        language, cat, book = found
        bid, current = book["id"], None
        payload = tickets.verify(secret_bytes, body.get("ticket"))
        if payload and payload["book_token"] == body.get("book_token"):
            current = payload["index"]
        total = rt.shelf.passage_count(language, bid)
        index = draw.pick_passage_index(total, lambda i: cat.passage_key(bid, i),
                                        set(clean_tokens(body.get("seen"))), rng(), current)
        if index is None:
            return fail("no_other_passage", "This book has no other passage available. Reveal it or spin another book.", 200,
                        language=language)
        ticket = make_ticket(language, cat, bid, index)
        if not ticket:
            return fail("unknown_book", "That book is no longer on the shelf. Spin for a new one.")
        return jsonify(ok=True, **ticket)

    @app.post("/api/book/reveal")
    def reveal():
        """The same card the ticket carries, asked for by token: used when the page has no card (a reopened history entry)."""
        body = body_json()
        found = find_book(body.get("book_token"), body.get("language"))
        if not found:
            return fail("unknown_book", "That book is no longer available. Spin for a new one.")
        language, cat, book = found
        payload = tickets.verify(secret_bytes, body.get("ticket"))
        index = payload["index"] if payload and payload["book_token"] == body.get("book_token") else None
        analytics.log_event(db_path, "book_revealed", book["id"], f"{book['id']}:{index}" if index is not None else None)
        rt.shelf.note_interest(language, book["id"], "reveal")
        return jsonify(ok=True, language=language, book=book_card(language, cat, book, index))

    @app.post("/api/event")
    def event():
        body = body_json()
        name = body.get("event")
        if name not in EVENT_NAMES:
            return fail("unknown_event", "That event is not accepted.")
        found, passage_id = find_book(body.get("book_token"), body.get("language")), None
        payload = tickets.verify(secret_bytes, body.get("ticket"))
        if payload and found and payload["book_token"] == body.get("book_token"):
            passage_id = f"{found[2]['id']}:{payload['index']}"
        if not found:
            return fail("unknown_book", "That book is not on the shelf.")
        language, _cat, book = found
        analytics.log_event(db_path, name, book["id"], passage_id, book.get("is_demo") is True)
        if name in EVENT_INTEREST:
            rt.shelf.note_interest(language, book["id"], EVENT_INTEREST[name])
        return jsonify(ok=True, language=language)

    @app.get("/go/<kind>/<token>")
    def go(kind, token):
        found = find_book(token) if kind in LINK_KINDS else None
        url = found[1].links_for(found[2]).get(kind) if found else None
        if not url:
            return render_template("about.html", site=app.config["SITE"], missing_link=True,
                                   language=active_language()), 404
        language, _cat, book = found
        analytics.log_event(db_path, f"{kind}_link_clicked", book["id"], None, book.get("is_demo") is True)
        rt.shelf.note_interest(language, book["id"], "link")
        return redirect(url, 302)

    # ---- Registry Center (admin only: needs FW_ADMIN_TOKEN; everything else answers 404/401) ---------------------------
    def admin_gate():
        if not app.config["ADMIN_TOKEN"]:
            return fail("not_found", "Not found.", 404)
        if not admin_ok():
            return fail("unauthorized", "Admin token required.", 401)
        return None

    def book_row(b):
        keys = ("book_id", "provider", "provider_id", "language", "title", "author", "pool_status", "status_reason", "rights_status",
                "rights_territory", "rights_commercial", "rights_expires", "rights_note", "attribution", "text_status", "text_error",
                "revision", "metadata_status", "updated_at")
        return {k: b.get(k) for k in keys}

    @app.get("/admin/registry")
    def registry_center():
        if not app.config["ADMIN_TOKEN"]:
            return fail("not_found", "Not found.", 404)
        return render_template("admin_registry.html")

    @app.get("/api/admin/registry/summary")
    def admin_summary():
        if (denied := admin_gate()):
            return denied
        return jsonify(ok=True, registry=rt.registry.summary(), universe={"counts": rt.universe.counts, "generated_at": rt.universe.generated_at,
                                                                               "available": rt.universe.available, "ineligible": len(rt.universe.ineligible)},
                       worker=rt.worker.status(), metrics=metrics.snapshot(), queue_wait=round(rt.worker.estimated_wait(), 1),
                       percentile_ready={code: rt.registry.complete(code) for code in LANGUAGES},
                       percentile_progress={code: rt.registry.census_progress(code) for code in LANGUAGES})

    @app.get("/api/admin/registry/books")
    def admin_books():
        if (denied := admin_gate()):
            return denied
        arg = request.args.get
        def number(name, default):
            try:
                return int(arg(name, default))
            except ValueError:
                return default
        found = rt.registry.search(q=(arg("q") or "")[:80], language=arg("language") or None, pool=arg("pool") or None, rights=arg("rights") or None,
                                   provider=arg("provider") or None, text=arg("text") or None, limit=number("limit", 50), offset=number("offset", 0))
        return jsonify(ok=True, total=found["total"], books=[book_row(b) for b in found["books"]])

    @app.get("/api/admin/registry/imports")
    def admin_imports():
        if (denied := admin_gate()):
            return denied
        found = rt.registry.search(provider="author", limit=100)
        return jsonify(ok=True, total=found["total"], books=[{**book_row(b), "blockers": rt.registry.blockers(b["book_id"])} for b in found["books"]])

    @app.get("/api/admin/registry/sources")
    def admin_sources():
        if (denied := admin_gate()):
            return denied
        return jsonify(ok=True, providers=rt.registry.provider_status(), guards={k: g.status() for k, g in rt.guards.items()},
                       catalogue=rt.sync.status(), gutendex={"enabled": rt.gutendex.enabled, "due": rt.gutendex.due(), "census": rt.gutendex.census, "census_languages": rt.gutendex.census_languages,
                                                              "interval_hours": rt.gutendex.interval / 3600})

    def registry_action(fn, *args, rebuild=False, **kw):
        try:
            book = fn(*args, **kw)
        except RegistryError as exc:
            return fail("refused", str(exc), 400)
        rt.universe.reload()                                   # shrinking changes (pause, archive, withdraw) apply immediately
        if rebuild:
            rt.sync.rebuild_in_background()                    # only a rebuild can ADD a book to the index
        return jsonify(ok=True, book=book_row(book), rebuild=bool(rebuild))

    @app.post("/api/admin/registry/books/<book_id>/pool")
    def admin_pool(book_id):
        if (denied := admin_gate()):
            return denied
        body = body_json()
        status = body.get("status")
        return registry_action(rt.registry.set_pool_status, book_id, status, str(body.get("reason") or "")[:200], rebuild=status == "active")

    @app.post("/api/admin/registry/books/<book_id>/rights")
    def admin_rights(book_id):
        if (denied := admin_gate()):
            return denied
        body = body_json()
        text = lambda key: (str(body[key])[:200] if body.get(key) is not None else None)
        return registry_action(rt.registry.set_rights, book_id, body.get("status"), territory=text("territory"), commercial=body.get("commercial"),
                               attribution=text("attribution"), expires=text("expires"), note=text("note"))

    @app.post("/api/admin/registry/run/<name>")
    def admin_run(name):
        if (denied := admin_gate()):
            return denied
        jobs = {"catalogue": rt.sync.run, "gutendex": rt.gutendex.run, "scores": rt.popularity.refresh}
        if name not in jobs:
            return fail("unknown_provider", "Unknown provider.", 404)
        threading.Thread(target=jobs[name], name=f"fw-run-{name}", daemon=True).start()
        return jsonify(ok=True, started=name)

    @app.after_request
    def no_store_for_api(response):
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    hardening.apply(app, metrics=metrics)

    return app


if __name__ == "__main__":
    create_app().run(debug=False, port=5000, threaded=True)
