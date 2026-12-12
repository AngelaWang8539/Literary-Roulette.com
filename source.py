"""Safe Project Gutenberg text fetching and source-health management.

Three layers (readers only ever see the first; the others work in background workers):
  1. the prepared library (shelf.py): every book already prepared is served without contacting anyone;
  2. the verified mirror network: Gutenberg's own HTTPS mirrors, fastest healthy one first, a failing one is rested;
  3. Gutenberg's main site: only as an explicitly configured last resort (LR_ALLOW_WWW=1), never the first choice.
Redirects stay on trusted hosts, responses are size-capped, and unhealthy hosts are remembered.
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
from typing import NamedTuple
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
FETCH_BUDGET = 120  # seconds: after this, a book stops trying further mirrors and is retried later
USER_AGENT = fetchguard.user_agent()

class Mirror(NamedTuple):
    base: str
    layout: str      # "epub": <base>/<N>/pg<N>.txt   |   "tree": <base>/1/2/3/4/<N>/<N>-0.txt
    place: str


# Layer 2. The HTTPS entries of Project Gutenberg's own mirror list (https://www.gutenberg.org/MIRRORS.ALL), the only list we trust: Gutenberg asks
# automated downloads to use its mirrors, not its main site. "epub" is the generated collection (one UTF-8 file per book, one request), "tree" the
# main collection (digit tree; older books are <N>.txt or <N>-8.txt). Mirrors Gutenberg lists only over plain HTTP are left out on purpose.
MIRRORS = (
    Mirror("https://gutenberg.pglaf.org/cache/epub", "epub", "San Diego, US"),
    Mirror("https://mirror.cs.odu.edu/gutenberg-epub", "epub", "Virginia, US"),
    Mirror("https://mirror.cs.odu.edu/gutenberg", "tree", "Virginia, US"),
)
OFFICIAL_HOSTS = {          # trusted for redirects and catalogue addresses (Gutenberg's own names); NOT where downloads start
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


def _custom_mirrors():
    """Extra HTTPS mirrors from LR_MIRROR_BASES (comma separated). A plain base is a digit-tree mirror; prefix `epub:` for the generated layout."""
    mirrors = []
    for raw in (os.environ.get("LR_MIRROR_BASES") or "").split(","):
        value, layout = raw.strip().rstrip("/"), "tree"
        if value.startswith("epub:"):
            value, layout = value[5:], "epub"
        try:
            p = urlparse(value)
            if p.scheme != "https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.port not in (None, 443):
                continue
        except (TypeError, ValueError):
            continue
        mirrors.append(Mirror(value, layout, "added by LR_MIRROR_BASES"))
    return tuple(dict.fromkeys(mirrors))


def verified_mirrors():
    """The mirror network in the order to try it: Gutenberg's own HTTPS mirrors, then any you added."""
    return tuple(dict.fromkeys(MIRRORS + _custom_mirrors()))


def main_site_allowed():
    return (os.environ.get("LR_ALLOW_WWW") or "").strip().lower() in {"1", "true", "yes", "on"}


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
    """Accept HTTPS URLs on Gutenberg's own hosts or under a verified (or explicitly added) HTTPS mirror base."""
    try:
        p = urlparse(value)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or not host or p.username or p.password or p.port not in (None, 443):
            return False
        if host in OFFICIAL_HOSTS or host.endswith(".gutenberg.org"):
            return True
        return any(_base_matches(value, m.base) for m in verified_mirrors())
    except (TypeError, ValueError):
        return False


def _host(value):
    try:
        return (urlparse(value).hostname or "").lower()
    except (TypeError, ValueError):
        return ""


def source_hosts():
    hosts = [_host(m.base) for m in verified_mirrors()]
    if main_site_allowed():
        hosts.append("www.gutenberg.org")
    return tuple(dict.fromkeys(h for h in hosts if h))


def _book_urls(mirror, number):
    if mirror.layout == "epub":
        return [f"{mirror.base}/{number}/pg{number}.txt"]
    tree = "/".join(str(number)[:-1]) or "0"                  # 12345 -> 1/2/3/4 ; the single-digit books live under 0/
    return [f"{mirror.base}/{tree}/{number}/{number}{suffix}.txt" for suffix in ("-0", "", "-8")]


def mirror_urls(gid, supplied=()):
    """Every address to try for one book, in order: the verified mirrors (layer 2); then, only if LR_ALLOW_WWW=1, Gutenberg's own site
    (layer 3: the addresses the catalogue gave us, then the standard one)."""
    try:
        number = int(gid)
    except (TypeError, ValueError):
        raise ValueError("Gutenberg id must be a positive integer")
    if number <= 0:
        raise ValueError("Gutenberg id must be a positive integer")
    urls = [url for mirror in verified_mirrors() for url in _book_urls(mirror, number)]
    if main_site_allowed():
        urls += [u for u in supplied if isinstance(u, str) and trusted_url(u)]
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
        self._rates = {}            # smoothed bytes/second per host, learned from real downloads (not saved: it is relearned in a few books)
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

    def note_speed(self, host, nbytes, seconds):
        """Remember how fast this mirror really is for us, so the next downloads start with the fastest healthy one."""
        if nbytes > 0 and seconds > 0:
            with self._lock:
                old, rate = self._rates.get(str(host).lower()), nbytes / seconds
                self._rates[str(host).lower()] = rate if old is None else 0.7 * old + 0.3 * rate

    def fastest_first(self, urls):
        """Mirrors not measured yet come first (so each is measured once), then the fastest; the order inside one host is kept."""
        with self._lock:
            return sorted(urls, key=lambda u: -self._rates.get(_host(u), float("inf")))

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


# The most frequent Chinese characters, simplified and traditional forms. Real Chinese text is 40-70% these (classical, novels, modern prose alike); a file read
# with the wrong legacy encoding (Big5 as GBK or the reverse) scores 0-8%, because the garbage is spread over thousands of rare characters.
COMMON_HANZI = frozenset("一万三上下不与世业东两並个中为主么之九也书了事二于五些产人什从他代以们件会但位住体何作你使來便信個們做儿先兒入內全兩公关其内再军几出分刚別别到前剛力加动動化北十华却卻原去又友反发口只叫可合同名后向听员命和員問四回因国國在地场報場声处外多大天太头女她好如子学學安定实家實对将將對小少就山工己已市师带師帶常平年并幾应开张張当很後得從心性总情想意感應成我所手才打把报提放政教数數文新方於无日时明是時更書最會月有期本机来東样業樣機次正此死比民气氣水沒没法活海点為無然爲现現理生產用由电當發白的目相看真眼着知神种種立笑第等系給經總经给美老者而聲聽能自與華萬著處虽行表被裏裡西要見见話說话说走起路身車軍车过还这进這通進過道還那部都里重金長长門開間關门问间难雖難電面頭馬马體高麼點")
MIN_HANZI_SHARE = 0.15


def hanzi_plausibility(text):
    """Share of the Chinese characters in `text` that are very common ones; None when there are too few to judge."""
    han = [ch for ch in text[:20000] if "\u3400" <= ch <= "\u9fff"]
    if len(han) < 40:
        return None
    return sum(ch in COMMON_HANZI for ch in han) / len(han)


def decode_bytes(raw, language=None):
    # Strict UTF-8 always takes priority.
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    if language == "zh":
        # Big5 and GB18030 both accept almost any bytes, so "decodes without an error" proves nothing: reading a Big5 file as GBK (or the
        # reverse) gives clean-looking garbage. Decode with every plausible encoding and keep the one whose text reads as Chinese.
        guess = None
        try:
            from charset_normalizer import from_bytes
            best = from_bytes(raw).best()
            guess = best.encoding if best else None
        except Exception:
            pass
        candidates = [guess, "gb18030", "big5hkscs"] + (["utf-16"] if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else [])
        best_text, best_score = None, -1.0
        for encoding in dict.fromkeys(c for c in candidates if c):
            try:
                text = raw.decode(encoding)
            except (UnicodeDecodeError, LookupError):
                continue
            score = hanzi_plausibility(text)
            score = 0.0 if score is None else score
            if score > best_score:
                best_text, best_score = text, score
        if best_text is not None:
            return best_text
    else:
        # Older Western books are Latin-1 / Windows-1252. (Trying Big5 here would turn every accented letter into a Chinese character.)
        for encoding in ("cp1252", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue

    return raw.decode("utf-8", errors="replace")


_MOJIBAKE = re.compile("\u00c3[\u0080-\u00bf]|\u00e2\u20ac|\u00c2[\u00a0-\u00bf]")      # "Ã©", "â€™", "Â ": UTF-8 that was read as Latin-1


def readable_problem(text, language):
    """Why this text must NOT be published, or None. Cheap checks that stop a wrongly decoded file before any reader sees it."""
    sample = text[:20000]
    if sample.count("\ufffd") > max(3, len(sample) * 0.002):
        return "contains many broken characters"
    if language == "zh":
        share = hanzi_plausibility(sample)
        if share is not None and share < MIN_HANZI_SHARE:
            return "does not read as Chinese (the file was probably decoded with the wrong text encoding)"
        return None
    if len(re.findall("[\u3400-\u9fff]", sample)) > len(sample) * 0.01:
        return "contains Chinese characters that do not belong in this language (the wrong text encoding)"
    if len(_MOJIBAKE.findall(sample)) > max(3, len(sample) * 0.001):
        return "shows the marks of a text read with the wrong encoding"
    return None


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
    """Layer 2 then (only if configured) layer 3: the fastest healthy verified mirror first; a failing host is skipped for the rest of this book and
    rested; only after every mirror was actually checked is the book called missing."""
    language, gid = book["language"], int(book["gutenberg_id"])
    supplied = book.get("text_urls") or ([book.get("text_url")] if book.get("text_url") else [])
    urls = mirror_urls(gid, supplied)
    if health is not None:
        urls = health.fastest_first(urls)

    raw, errors, skipped, down, started = None, [], False, set(), time.monotonic()
    for url in urls:
        host = _host(url)
        if host in down:                                   # this host just failed for this book: its other addresses would only wait too
            continue
        if errors and time.monotonic() - started > FETCH_BUDGET:
            break                                          # never hold a worker for minutes: the book is retried later
        if health is not None and not health.reserve(host):
            skipped = True
            continue
        began = time.monotonic()
        try:
            raw = downloader(url, gid, progress=progress) if progress else downloader(url, gid)
            if health is not None:
                health.ok(host)
                health.note_speed(host, len(raw), time.monotonic() - began)
            break
        except SourceError as exc:
            errors.append(exc)
            if isinstance(exc, TransientSourceError):
                down.add(host)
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

    text = clean_for_language(decode_bytes(raw, language=language), language)
    if len(text.strip()) < MIN_CHARS.get(language, DEFAULT_MIN_CHARS):
        raise PermanentSourceError(f"eBook #{gid} did not yield enough readable text.")
    return text
