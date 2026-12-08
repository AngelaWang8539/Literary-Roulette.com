"""Two things seen in the Render logs after the reliability deploy:
1. every page answered 500 "LookupError: unknown encoding: idna";
2. a downloaded book was reported as a failed preparation because the registry database was locked."""
import codecs
import sqlite3
import sys
import unittest

import encodings
import prep
import runtime
from tests import test_core as core
from tests.test_reliability import ReliabilityBase


def _forget_cached_codecs():
    """Unregistering any search function makes Python drop its cache of codecs it has already found."""
    probe = lambda name: None
    codecs.register(probe); codecs.unregister(probe)


class IdnaCodecTests(unittest.TestCase):
    def setUp(self):
        self._module = sys.modules.get("encodings.idna")
        self.addCleanup(self._restore)

    def _restore(self):
        if self._module is not None:
            sys.modules["encodings.idna"] = self._module
        else:
            sys.modules.pop("encodings.idna", None)
        encodings._cache.pop("idna", None)

    def test_a_healthy_interpreter_keeps_the_real_codec(self):
        self.assertTrue(runtime.ensure_idna_codec())
        self.assertEqual("www.gutenberg.org".encode("idna"), b"www.gutenberg.org")

    def test_a_broken_codec_import_is_survived_and_hostnames_still_encode(self):
        sys.modules["encodings.idna"] = None                    # the import fails, as it did on Render
        encodings._cache.pop("idna", None)
        _forget_cached_codecs()
        with self.assertRaises(LookupError):
            "a.com".encode("idna")
        with self.assertLogs("literary_roulette.runtime", "ERROR"):
            self.assertFalse(runtime.ensure_idna_codec())      # logs the real reason, then repairs
        self.assertEqual("literaryroulette-com.onrender.com".encode("idna").decode("ascii"), "literaryroulette-com.onrender.com")
        self.assertEqual(b"x.org".decode("idna"), "x.org")
        with self.assertRaises(UnicodeError):
            "bücher.example".encode("idna")                     # the stand-in is ASCII-only and says so
        self.addCleanup(lambda: (codecs.unregister(runtime.ensure_idna_codec.stand_in), _forget_cached_codecs()))


class RegistryBusyTests(ReliabilityBase):
    def test_a_locked_registry_does_not_turn_a_published_book_into_a_failed_job(self):
        w, record = self.rt.worker, self.rt.universe.random_candidates("en", 1, __import__("random").Random(3))[0]
        real, calls = self.rt.registry.mark_text, []

        def locked(*args, **kwargs):
            calls.append(args)
            raise sqlite3.OperationalError("database is locked")
        self.rt.registry.mark_text = locked
        try:
            w.enqueue(prep.COLD, "en", record, 0)
            with self.assertLogs("literary_roulette.prep", "WARNING") as logs:
                w.run_pending()
        finally:
            self.rt.registry.mark_text = real
        self.assertTrue(self.rt.shelf.has("en", record["id"]))             # the book is live
        self.assertEqual(w._jobs, {}); self.assertEqual(w._failed, {})       # not retried, not failed
        self.assertEqual(len(calls), 1)
        self.assertTrue(any("registry was busy" in line for line in logs.output))
        self.assertTrue(self.rt.registry.is_eligible(record["id"]))        # still drawable without the mark


if __name__ == "__main__":
    unittest.main()


class StarterBooksAreClearedTests(unittest.TestCase):
    """The curated starter books are all Project Gutenberg editions, the same source as the whole catalogue. A strict launch
    (LR_ALLOW_PENDING_RIGHTS=0) hides every book whose rights are not cleared, so none of them may be left 'pending_verification'."""

    def test_every_shipped_starter_book_has_a_cleared_rights_status(self):
        import json
        from pathlib import Path
        from library import RIGHTS_CLEARED
        root = Path(__file__).resolve().parent.parent / "data"
        total = 0
        for name in ("books.json", "fr/books.json", "zh/books.json"):
            for book in json.loads((root / name).read_text(encoding="utf-8")):
                total += 1
                self.assertIn(book["rights_status"], RIGHTS_CLEARED, (name, book["id"]))
        self.assertEqual(total, 40 + 16 + 13)


class PercentileSpeedTests(unittest.TestCase):
    """Reveal asks for a popularity rank. It used to scan the whole population twice per click; now it ranks inside a cached sorted list."""

    def build(self, n=400):
        import random
        import sqlite3 as sql
        import tempfile
        from pathlib import Path
        import registry
        path = Path(tempfile.mkdtemp()) / "r.sqlite"
        self.addCleanup(lambda: None)
        self.reg, self.now = registry.Registry(path), 5_000_000.0
        self.reg._clock = lambda: self.now
        self.reg.import_gutenberg([{"gutenberg_id": str(i), "languages": "en", "title": f"Book {i}", "authors": "A", "subjects": "", "bookshelves": ""} for i in range(1, n + 1)])
        rng = random.Random(4)
        self.values = {i: rng.choice([10, 10, 20, 35, 500, 9000, rng.randint(1, 100000)]) for i in range(1, n + 1)}      # includes ties
        con = sql.connect(path)
        con.executemany("INSERT INTO popularity_latest (book_id, provider, metric, period, language, value, rank, observed_at, status) VALUES (?,?,?,?,?,?,?,?,?)",
                        [(f"pg-en-{i}", "gutendex", "download_count", "all", "en", v, None, self.now, "ok") for i, v in self.values.items()])
        con.commit(); con.close()
        self.reg.complete = lambda *a, **k: True

    def test_rank_matches_the_competition_rank_with_ties(self):
        self.build()
        for i in (1, 7, 123, 399):
            v = self.values[i]
            expected = 1 + sum(1 for x in self.values.values() if x > v)
            got = self.reg.percentile(f"pg-en-{i}")
            self.assertEqual((got["rank"], got["total"], got["value"]), (expected, len(self.values), v))

    def test_later_reveals_do_not_scan_the_population_again_and_a_stale_list_refreshes_in_the_background(self):
        import threading
        self.build()
        self.reg.percentile("pg-en-5")
        builds = []
        real = self.reg._build_population
        self.reg._build_population = lambda *a: (builds.append(1), real(*a))[1]
        for i in range(2, 30):
            self.reg.percentile(f"pg-en-{i}")
        self.assertEqual(builds, [])                                     # served from the cached list
        key = ("en", "gutendex", "download_count")
        _expires, values, _ = self.reg._population_cache[key]
        self.reg._population_cache[key] = (0, values, False)             # the list is now older than its ttl
        answer = self.reg.percentile("pg-en-9")
        self.assertIsNotNone(answer)                                     # answered at once from the old list ...
        for t in threading.enumerate():
            if t.name == "population-refresh":
                t.join(5)
        self.assertEqual(len(builds), 1)                                 # ... while exactly one refresh ran
