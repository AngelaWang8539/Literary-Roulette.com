#!/usr/bin/env python3
"""Safely install the missing Literary Roulette source-safety 0.9 implementation.

Run from the repository root:
    python install_source_hardening_0_9.py

The script creates .pre-source-hardening-0.9.bak files before writing. It deliberately
preserves all unrelated code and normalizes library_target's default to 100.
"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent

SOURCE_CODE = r'''"""Safe Project Gutenberg text fetching and source-health management.

All downloads run in background workers. The source module tries trusted mirrors,
keeps redirects on trusted hosts, caps response size, and remembers unhealthy hosts.
"""
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlparse

import fetchguard
import textproc
from fetchguard import RateGate, SharedRateGate  # re-exported for existing callers

START_RE = re.compile(r"\*{3,}\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK[^\n]*\*{3,}", re.I)
END_RE = re.compile(r"\*{3,}\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK", re.I)
MIN_CHARS = {"zh": 300}
DEFAULT_MIN_CHARS = 500
CONNECT_TIMEOUT = 8
TOTAL_DEADLINE = 45
MAX_BYTES = 60_000_000
MAX_TEXT_BYTES = MAX_BYTES  # backwards-compatible name
USER_AGENT = fetchguard.user_agent()

DEFAULT_MIRRORS = (
    "https://gutenberg.pglaf.org",
    "https://aleph.gutenberg.org",
)
OFFICIAL_HOSTS = {
    "gutenberg.pglaf.org",
    "aleph.gutenberg.org",
    "gutenberg.org",
    "www.gutenberg.org",
    "dev.gutenberg.org",
}


class SourceError(Exception):
    """Base source error. Permanent errors are not retried; transient errors may be."""
    permanent = False

    def __init__(self, message, *, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class PermanentSourceError(SourceError):
    permanent = True


class TransientSourceError(SourceError):
    permanent = False


class BlockedSourceError(TransientSourceError):
    """A provider refused the request (typically HTTP 403 or 429)."""
    def __init__(self, message, *, code=None, retry_after=None):
        super().__init__(message, retry_after=retry_after)
        self.blocked = True
        self.code = code


class SourceResting(TransientSourceError):
    """All usable mirrors are temporarily resting; wait before retrying this book."""
    def __init__(self, wait):
        self.wait = max(0.0, float(wait))
        super().__init__(f"Project Gutenberg mirrors are resting; retry in about {self.wait:.0f} seconds.",
                         retry_after=self.wait)


def _custom_bases():
    bases = []
    for raw in (os.environ.get("LR_MIRROR_BASES") or "").split(","):
        value = raw.strip().rstrip("/")
        if not value:
            continue
        try:
            p = urlparse(value)
            if p.scheme != "https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.port not in (None, 443):
                continue
            bases.append(value)
        except (TypeError, ValueError):
            continue
    return tuple(dict.fromkeys(bases))


def _base_matches(value, base):
    try:
        p, b = urlparse(value), urlparse(base)
        if p.scheme != "https" or (p.hostname or "").lower() != (b.hostname or "").lower():
            return False
        if p.port not in (None, 443) or p.username or p.password:
            return False
        prefix = (b.path or "").rstrip("/")
        path = p.path or "/"
        return not prefix or path == prefix or path.startswith(prefix + "/")
    except (TypeError, ValueError):
        return False


def trusted_url(value):
    """Accept HTTPS URLs on the official mirrors or under an explicitly configured HTTPS mirror base."""
    try:
        p = urlparse(value)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or not host or p.username or p.password or p.port not in (None, 443):
            return False
        if host in OFFICIAL_HOSTS or host.endswith(".gutenberg.org"):
            return True
        return any(_base_matches(value, base) for base in _custom_bases())
    except (TypeError, ValueError):
        return False


def _host(value):
    try:
        return (urlparse(value).hostname or "").lower()
    except (TypeError, ValueError):
        return ""


def source_hosts():
    hosts = [_host(x) for x in DEFAULT_MIRRORS]
    hosts.extend(_host(base) for base in _custom_bases())
    if (os.environ.get("LR_ALLOW_WWW") or "").strip().lower() in {"1", "true", "yes", "on"}:
        hosts.append("www.gutenberg.org")
    return tuple(dict.fromkeys(h for h in hosts if h))


def mirror_urls(gid):
    """Return the preferred mirror chain; www is opt-in and always last."""
    try:
        number = int(gid)
    except (TypeError, ValueError):
        raise ValueError("Gutenberg id must be a positive integer")
    if number <= 0:
        raise ValueError("Gutenberg id must be a positive integer")
    gid_text = str(number)
    urls = [f"{base}/cache/epub/{number}/pg{number}.txt" for base in DEFAULT_MIRRORS]

    # Additional HTTPS mirrors use Gutenberg's classic digit-tree layout.
    directory = "/".join(gid_text[:-1])
    relative_dir = f"{directory + '/' if directory else ''}{gid_text}/"
    for base in _custom_bases():
        root = base.rstrip("/") + "/"
        urls.append(urljoin(root, relative_dir + f"{gid_text}-0.txt"))
        urls.append(urljoin(root, relative_dir + f"{gid_text}.txt"))

    allow_www = (os.environ.get("LR_ALLOW_WWW") or "").strip().lower() in {"1", "true", "yes", "on"}
    if allow_www:
        urls.append(f"https://www.gutenberg.org/cache/epub/{number}/pg{number}.txt")
    return list(dict.fromkeys(urls))


def plain_text_url(formats):
    for key, value in (formats or {}).items():
        if str(key).lower().startswith("text/plain") and isinstance(value, str) and trusted_url(value):
            return value
    return None


class _TrustedRedirects(urllib.request.HTTPRedirectHandler):
    """Reject redirects that leave the trusted official/configured mirror set."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(getattr(req, "full_url", ""), newurl)
        if not trusted_url(target):
            raise PermanentSourceError(f"Blocked an untrusted redirect target: {target}")
        return super().redirect_request(req, fp, code, msg, headers, target)


class SourceHealth:
    """Persistent per-host circuit state with one recovery probe and exponential resting periods."""
    BASE_REST = 120.0
    MAX_REST = 3600.0
    BLOCK_REST = 1800.0
    FAILURE_THRESHOLD = 3

    def __init__(self, path=None, *, clock=time.time, rng=None):
        self.path = Path(path) if path is not None else None
        self._clock = clock
        self._rng = rng or random.Random()
        self._lock = threading.RLock()
        self._records = {}
        self._load()

    def _load(self):
        if not self.path:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._records = {
                    str(host): {
                        "failures": max(0, int(rec.get("failures", 0))),
                        "blocked": max(0, int(rec.get("blocked", 0))),
                        "level": max(0, int(rec.get("level", 0))),
                        "rest_until": float(rec.get("rest_until", 0.0)),
                        "probing": bool(rec.get("probing", False)),
                    }
                    for host, rec in data.items() if isinstance(rec, dict)
                }
        except (OSError, ValueError, TypeError):
            self._records = {}

    def _save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._records, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            # Health reporting must never crash a background book-preparation worker.
            pass

    def fail(self, host, *, blocked=False, immediate=False, retry_after=None):
        host = str(host or "").lower()
        if not host:
            return
        with self._lock:
            now = self._clock()
            rec = self._records.setdefault(host, {"failures": 0, "blocked": 0, "level": 0,
                                                   "rest_until": 0.0, "probing": False})
            was_probe = rec["probing"]
            rec["probing"] = False
            if retry_after is not None:
                delay = min(self.MAX_REST, max(0.0, float(retry_after)))
                rec["rest_until"] = now + delay
            elif immediate:
                rec["rest_until"] = now + self.BLOCK_REST
            elif blocked:
                rec["blocked"] += 1
                if rec["blocked"] >= 2:
                    rec["rest_until"] = now + self.BLOCK_REST
            elif was_probe:
                rec["level"] = max(1, rec["level"] + 1)
                delay = min(self.MAX_REST, self.BASE_REST * (2 ** (rec["level"] - 1)))
                rec["rest_until"] = now + delay * (0.5 + self._rng.random())
            else:
                rec["failures"] += 1
                if rec["failures"] >= self.FAILURE_THRESHOLD:
                    rec["level"] = max(1, rec["level"])
                    delay = min(self.MAX_REST, self.BASE_REST * (2 ** (rec["level"] - 1)))
                    rec["rest_until"] = now + delay * (0.5 + self._rng.random())
            self._save()

    def ok(self, host):
        with self._lock:
            self._records.pop(str(host or "").lower(), None)
            self._save()

    def reserve(self, host):
        host = str(host or "").lower()
        if not host:
            return False
        with self._lock:
            rec = self._records.get(host)
            if not rec:
                return True
            now = self._clock()
            if rec["rest_until"] > now:
                return False
            if rec["probing"]:
                return False
            if rec["rest_until"] > 0:
                rec["probing"] = True
                self._save()
            return True

    def rest_left(self, host):
        with self._lock:
            rec = self._records.get(str(host or "").lower())
            return max(0.0, rec["rest_until"] - self._clock()) if rec else 0.0

    def rest_left_all(self, hosts):
        return max((self.rest_left(host) for host in hosts), default=0.0)

    def state(self, hosts):
        hosts = tuple(dict.fromkeys(str(h).lower() for h in hosts if h))
        if not hosts:
            return "ok"
        with self._lock:
            now = self._clock()
            unavailable = []
            for host in hosts:
                rec = self._records.get(host)
                unavailable.append(bool(rec and (rec["rest_until"] > now or rec["probing"])))
            if all(unavailable):
                return "down"
            if any(unavailable):
                return "degraded"
            return "ok"

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self._records))


def clean_gutenberg_text(raw):
    text = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    start = START_RE.search(text)
    if start:
        text = text[start.end():]
    end = END_RE.search(text)
    if end:
        text = text[:end.start()]
    return re.sub(r"\n{4,}", "\n\n\n", text).strip()


def decode_bytes(raw):
    for encoding in ("utf-8-sig", "utf-8", "big5", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def clean_for_language(text, language):
    if language == "zh":
        text = clean_gutenberg_text(text)
        try:
            from opencc import OpenCC
        except ImportError as exc:
            raise PermanentSourceError("Chinese conversion needs OpenCC: python3 -m pip install opencc-python-reimplemented") from exc
        return OpenCC("t2s").convert(text)
    cleaned, _info = textproc.clean_book_text(text)
    return cleaned if cleaned and len(cleaned.strip()) >= DEFAULT_MIN_CHARS else clean_gutenberg_text(text)


def download(url, gid, *, timeout=CONNECT_TIMEOUT, deadline=TOTAL_DEADLINE, opener=None, progress=None):
    """Fetch one trusted mirror once, with redirect validation and a hard response-size cap."""
    started = time.monotonic()
    if not trusted_url(url):
        raise PermanentSourceError(f"eBook #{gid} has no trusted https plain-text URL.")
    if opener is None:
        built = urllib.request.build_opener(_TrustedRedirects())
        opener = lambda req, timeout=None: built.open(req, timeout=timeout)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Connection": "close"})
    try:
        with opener(req, timeout=timeout) as response:
            headers = response.headers
            content_type = headers.get_content_type().lower() if hasattr(headers, "get_content_type") else ""
            try:
                size = int(headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                size = 0
            if size > MAX_BYTES:
                raise PermanentSourceError(f"eBook #{gid}: the file is larger than the {MAX_BYTES:,}-byte safety limit.")
            chunks, got = [], 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                got += len(chunk)
                if got > MAX_BYTES:
                    raise PermanentSourceError(f"eBook #{gid}: the file is larger than the {MAX_BYTES:,}-byte safety limit.")
                chunks.append(chunk)
                if progress:
                    progress(got / size if size else None, got)
                if time.monotonic() - started > deadline:
                    raise TransientSourceError(f"eBook #{gid}: the server was too slow (over {deadline} s)")
            raw = b"".join(chunks)
    except urllib.error.HTTPError as exc:
        retry_after = fetchguard.parse_retry_after(exc.headers.get("Retry-After") if exc.headers else None)
        if exc.code in (403, 429):
            raise BlockedSourceError(f"eBook #{gid}: HTTP {exc.code}", code=exc.code, retry_after=retry_after) from exc
        if exc.code in (408, 425, 500, 502, 503, 504):
            raise TransientSourceError(f"eBook #{gid}: HTTP {exc.code}", retry_after=retry_after) from exc
        raise PermanentSourceError(f"eBook #{gid}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TransientSourceError(f"eBook #{gid}: {getattr(exc, 'reason', exc)}") from exc
    if content_type in ("text/html", "application/json", "application/xhtml+xml") or \
            raw[:512].lstrip().lower().startswith((b"<!doctype html", b"<html", b'{"error"')):
        raise PermanentSourceError(f"eBook #{gid} returned an error page instead of book text.")
    return raw


def fetch_clean_text(book, *, downloader=download, progress=None, health=None):
    """Try official mirrors and configured extras; only mark missing after every mirror was actually checked."""
    language, gid = book["language"], int(book["gutenberg_id"])
    urls = mirror_urls(gid)
    supplied = book.get("text_urls") or ([book.get("text_url")] if book.get("text_url") else [])
    for url in supplied:
        if isinstance(url, str) and trusted_url(url) and url not in urls:
            urls.append(url)

    raw, errors, skipped = None, [], False
    for url in urls:
        host = _host(url)
        if health is not None and not health.reserve(host):
            skipped = True
            continue
        try:
            raw = downloader(url, gid, progress=progress) if progress else downloader(url, gid)
            if health is not None:
                health.ok(host)
            break
        except SourceError as exc:
            errors.append(exc)
            if health is not None:
                if isinstance(exc, BlockedSourceError):
                    health.fail(host, blocked=True, immediate=(exc.code == 429), retry_after=exc.retry_after)
                elif isinstance(exc, TransientSourceError):
                    health.fail(host, retry_after=exc.retry_after)
                else:
                    # A 404 proves that this host answered; the book may simply not exist on this mirror.
                    health.ok(host)

    if raw is None:
        if skipped:
            wait = health.rest_left_all(source_hosts()) if health is not None else 1.0
            raise SourceResting(max(1.0, wait))
        if errors and all(e.permanent for e in errors):
            raise errors[-1]
        transient = next((e for e in reversed(errors) if not e.permanent), None)
        if transient:
            raise transient
        raise PermanentSourceError(f"eBook #{gid} has no trusted https plain-text URL.")

    text = clean_for_language(decode_bytes(raw), language)
    if len(text.strip()) < MIN_CHARS.get(language, DEFAULT_MIN_CHARS):
        raise PermanentSourceError(f"eBook #{gid} did not yield enough readable text.")
    return text
'''


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one matching block, found {count}; no files have been written")
    return text.replace(old, new, 1)


def main() -> int:
    source_path = ROOT / "source.py"
    prep_path = ROOT / "prep.py"
    runtime_path = ROOT / "runtime.py"
    readme_path = ROOT / "README.md"
    for p in (source_path, prep_path, runtime_path, readme_path):
        if not p.is_file():
            raise RuntimeError(f"Run this script from the Literary Roulette project root; missing {p.name}")

    old_source = source_path.read_text(encoding="utf-8")
    old_prep = prep_path.read_text(encoding="utf-8")
    old_runtime = runtime_path.read_text(encoding="utf-8")
    old_readme = readme_path.read_text(encoding="utf-8")

    if "class SourceHealth:" in old_source and "def mirror_urls(" in old_source:
        raise RuntimeError("source.py already appears to contain the 0.9 hardening layer; refusing to overwrite it")
    for marker in ("def trusted_url(value):", "def download(", "def fetch_clean_text("):
        if marker not in old_source:
            raise RuntimeError(f"Unexpected source.py version: missing {marker!r}")

    # Keep the user's selected library default at 100 without changing explicit runtime overrides.
    target_300 = 'kw.get("library_target", 300)'
    target_100 = 'kw.get("library_target", 100)'
    if target_300 in old_prep:
        old_prep = replace_once(old_prep, target_300, target_100, "library_target default")
    elif target_100 not in old_prep:
        raise RuntimeError("prep.py library_target default is neither the expected 300 nor 100; inspect it manually")

    readme_old_target = '| `LR_LIBRARY_TARGET` | `300` |'
    readme_new_target = '| `LR_LIBRARY_TARGET` | `100` |'
    if readme_old_target in old_readme:
        old_readme = replace_once(old_readme, readme_old_target, readme_new_target, "README library target")
    elif readme_new_target not in old_readme:
        raise RuntimeError("README.md library-target row is not the expected 300 or 100; inspect it manually")
    mirror_doc_anchor = '| `LR_SOURCE_CONCURRENCY` / `LR_SOURCE_MIN_INTERVAL` | `2` / `2.0` | Simultaneous downloads / seconds between downloads (Gutenberg courtesy). |'
    mirror_doc_rows = mirror_doc_anchor + '\n| `LR_MIRROR_BASES` | unset | Comma-separated extra HTTPS mirror base URLs; insecure HTTP bases are ignored. |\n| `LR_ALLOW_WWW` | `0` | Add `www.gutenberg.org` as the final fallback mirror when set to `1`. |'
    if '| `LR_MIRROR_BASES` |' not in old_readme:
        old_readme = replace_once(old_readme, mirror_doc_anchor, mirror_doc_rows, "README mirror settings")

    init_old = '        self._fail_streak, self._breaker_until = 0, 0.0\n'
    init_new = (
        '        self._fail_streak, self._breaker_until, self._breaker_level = 0, 0.0, 0\n'
        '        self.health = source.SourceHealth(self.state_dir / "source-health.json", clock=clock)\n'
    )
    if 'self.health = source.SourceHealth(' not in old_prep:
        old_prep = replace_once(old_prep, init_old, init_new, "PrepWorker source-health initialization")

    breaker_old = '''    def breaker_open(self):
        return self._clock() < self._breaker_until

    def _note_result(self, ok, transient=False):
        """Circuit breaker: a run of temporary failures (server down, blocked) pauses fetching instead of hammering Gutenberg."""
        if ok:
            self._fail_streak = 0
        elif transient:
            self._fail_streak += 1
            if self._fail_streak >= self.settings.breaker_threshold:
                self._breaker_until = self._clock() + self.settings.breaker_seconds
                self._fail_streak = 0
                log.warning("Too many temporary failures in a row: pausing downloads for %.0fs", self.settings.breaker_seconds)
'''
    breaker_new = '''    def breaker_remaining(self):
        local_left = max(0.0, self._breaker_until - self._clock())
        health = getattr(self, "health", None)
        source_left = health.rest_left_all(source.source_hosts()) if health else 0.0
        return max(local_left, source_left)

    def breaker_open(self):
        health = getattr(self, "health", None)
        source_down = bool(health and health.state(source.source_hosts()) == "down")
        return self._clock() < self._breaker_until or source_down

    def source_state(self):
        health = getattr(self, "health", None)
        return health.state(source.source_hosts()) if health else "ok"

    def _note_result(self, ok, transient=False):
        """Pause repeated transient failures with an escalating, capped cooldown."""
        if ok:
            self._fail_streak = 0
            self._breaker_until = 0.0
            self._breaker_level = 0
        elif transient:
            self._fail_streak += 1
            if self._fail_streak >= self.settings.breaker_threshold:
                level = max(0, getattr(self, "_breaker_level", 0))
                delay = min(3600.0, self.settings.breaker_seconds * (2 ** level))
                self._breaker_until = self._clock() + delay
                self._breaker_level = level + 1
                self._fail_streak = 0
                log.warning("Too many temporary failures in a row: pausing downloads for %.0fs", delay)
'''
    if 'def breaker_remaining(self):' not in old_prep:
        old_prep = replace_once(old_prep, breaker_old, breaker_new, "PrepWorker circuit-breaker methods")

    wait_old = 'self._finish(job, requeue_after=max(1.0, self._breaker_until - self._clock()), count_attempt=False)'
    wait_new = 'self._finish(job, requeue_after=max(1.0, self.breaker_remaining()), count_attempt=False)'
    if wait_old in old_prep:
        old_prep = replace_once(old_prep, wait_old, wait_new, "PrepWorker breaker wait")

    fetch_old = '                    text = self._fetch(book, progress=report)\n'
    fetch_new = '                    text = self._fetch(book, progress=report, health=self.health)\n'
    if fetch_old in old_prep:
        old_prep = replace_once(old_prep, fetch_old, fetch_new, "PrepWorker health-aware fetch")
    elif fetch_new not in old_prep:
        raise RuntimeError("Could not locate the default source.fetch_clean_text call in prep.py")

    if '    def source_notice(self):' not in old_runtime:
        anchor = '''    def starters(self, language):
        """The small bundled starter shelf. Used only while the full catalogue is closed or a fetch is slow."""
        ext = set(self.shelf.external_ids(language))
        return self._cached("starters", language, lambda cat: tuple(b for b in self.shelf.ids(language) if b not in ext and b in cat.books))
'''
        addition = anchor + '''
    def fallback_pool(self, language):
        """Ready IDs in draw order: the prepared lake first, followed by bundled starters."""
        return tuple(dict.fromkeys((*self.lake(language), *self.starters(language))))

    def source_notice(self):
        """A short status message for the UI; an empty string means all mirrors are healthy."""
        state = self.worker.source_state()
        if state == "down":
            return "Project Gutenberg mirrors are resting. Literary Roulette is serving its ready library while they recover."
        if state == "degraded":
            return "Some Project Gutenberg mirrors are resting; another mirror may still be available."
        return ""
'''
        old_runtime = replace_once(old_runtime, anchor, addition, "Runtime fallback/source-status methods")

    # All transformations succeeded in memory. Back up first, then write.
    updates = [(source_path, SOURCE_CODE), (prep_path, old_prep), (runtime_path, old_runtime), (readme_path, old_readme)]
    for path, _content in updates:
        backup = path.with_name(path.name + ".pre-source-hardening-0.9.bak")
        if not backup.exists():
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    for path, content in updates:
        path.write_text(content, encoding="utf-8")

    print("Installed the source-safety 0.9 implementation in:")
    print("  source.py")
    print("  prep.py")
    print("  runtime.py")
    print("  README.md")
    print("Backups created with suffix .pre-source-hardening-0.9.bak (existing backups were left untouched).")
    print("library_target default:", "100" if target_100 in old_prep else "CHECK MANUALLY")
    print("Next: python -m pytest -q")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        raise SystemExit(1)
