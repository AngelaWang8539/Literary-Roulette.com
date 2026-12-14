# Serving Folio Wanderer with Gunicorn

Start command (what Render runs):

```
gunicorn -c gunicorn.conf.py wsgi:app
```

`gunicorn.conf.py` reads three things: `PORT` (default 8000, the app listens on `0.0.0.0:PORT`), `WEB_CONCURRENCY` (processes, default **1**) and `FW_THREADS` (threads per process, default 8).
Every other setting is a `FW_` variable; the full list with defaults is the table in the [README](../README.md#settings).

## One process, many threads

By default there is **one** web process with the background worker inside it (`FW_EMBEDDED_WORKER=1`): it opens and refreshes the catalogue, prepares books and grows the shared library.
Keep it that way unless you need more: the library, the download queue and the polite pause between downloads live in each process, so more processes mean duplicated memory and more simultaneous downloads from Gutenberg.

If you do need several processes on one machine: set `FW_EMBEDDED_WORKER=0`, set `WEB_CONCURRENCY`, and run exactly one `python worker.py` beside them. All processes must see the same `instance/` folder.

## Notices

1. **One machine, one folder.** All processes share `instance/` (catalogue index, library, job progress, secret key, analytics). Use a local disk, not a network drive (SQLite locking). Several machines would need a shared database and object storage: `jobstate.py` and `shelf.py` are the two places to change.
2. **Never use `--preload`.** Each process starts its own small background threads.
3. **Never run two `worker.py`.** Catalogue refresh and library growth are meant to run once.
4. **A disk that is wiped on restart** (Render's free plan) loses the library, the analytics and, unless `FW_SECRET_KEY` is set, the signing key. The bundled catalogue snapshot and starter books make a restart usable at once, but plan for a persistent disk if you want the library and statistics to last.
5. **Health checks:** `/healthz` (up), `/api/ocean` (catalogue and library), `/api/shelf/status` (queue and circuit breaker; add the header `X-FW-Admin: <FW_ADMIN_TOKEN>` for job details).
6. **Circuit breaker:** after 6 temporary download failures in a row, new downloads pause for 2 minutes and draws are served from prepared books (and the page says so). `/api/shelf/status` shows `breaker_open`.
7. **Behind a proxy or CDN:** set `FW_TRUSTED_PROXIES` to the number of proxies, keep `proxy_read_timeout` around 30 s, enable compression and HTTPS there. Static files are served by the app.
8. **Run on boot (systemd, Linux):** one service for `gunicorn -c gunicorn.conf.py wsgi:app` (and one for `python worker.py` if you split the worker), same `WorkingDirectory`, same `Environment=FW_SECRET_KEY=...`.

## Quick load test

```
brew install hey      # macOS
hey -z 30s -c 50 -m POST -T application/json -d '{"count":3}' http://127.0.0.1:8000/api/draw
```

Watch `/api/shelf/status`: with a cold library most answers come back as pending picks, and when the queue is long some replies switch to prepared books (`shed` in the answer). Re-run once the library has grown to see warm speed.
