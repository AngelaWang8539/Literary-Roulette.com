"""Where books come from: the prepared library first (layer 1), then the verified mirror network (layer 2), Gutenberg's main site only as an
explicitly configured last resort (layer 3); fastest healthy mirror first; a failing mirror is skipped and rested."""
import os
import unittest
from unittest import mock

import source
from tests.fixtures import fake_gutenberg

TEXT = fake_gutenberg(paragraphs=60).encode("utf-8")
BOOK = {"language": "en", "gutenberg_id": 12345,
        "text_urls": ["https://dev.gutenberg.org/cache/epub/12345/pg12345.txt", "https://www.gutenberg.org/cache/epub/12345/pg12345.txt"]}      # what the catalogue hands every book


def env(**kw):
    return mock.patch.dict(os.environ, {"LR_MIRROR_BASES": "", "LR_ALLOW_WWW": "", **kw})


class MirrorTableTests(unittest.TestCase):
    def test_every_verified_mirror_is_https_on_a_known_host_with_a_known_layout(self):
        with env():
            mirrors = source.verified_mirrors()
        self.assertEqual({urlparse_host(m.base) for m in mirrors}, {"gutenberg.pglaf.org", "mirror.cs.odu.edu"})      # the HTTPS entries of Gutenberg's own list
        for m in mirrors:
            self.assertTrue(m.base.startswith("https://") and not m.base.endswith("/"), m)
            self.assertIn(m.layout, ("epub", "tree"))
            self.assertTrue(source.trusted_url(m.base + "/1/x.txt"), m)

    def test_addresses_follow_each_layout_exactly(self):
        with env():
            self.assertEqual(source.mirror_urls(12345), [
                "https://gutenberg.pglaf.org/cache/epub/12345/pg12345.txt",                      # generated collection: one request, one UTF-8 file
                "https://mirror.cs.odu.edu/gutenberg-epub/12345/pg12345.txt",
                "https://mirror.cs.odu.edu/gutenberg/1/2/3/4/12345/12345-0.txt",                # main collection: digit tree
                "https://mirror.cs.odu.edu/gutenberg/1/2/3/4/12345/12345.txt",
                "https://mirror.cs.odu.edu/gutenberg/1/2/3/4/12345/12345-8.txt"])
            self.assertTrue(source.mirror_urls(5)[2].endswith("/gutenberg/0/5/5-0.txt"))      # single-digit books live under 0/
            for bad in (0, -3, "x", None):
                with self.assertRaises(ValueError):
                    source.mirror_urls(bad)

    def test_the_main_site_is_never_in_the_default_chain_and_is_last_when_allowed(self):
        with env():
            self.assertFalse([u for u in source.mirror_urls(12345, BOOK["text_urls"]) if "www." in u or "dev." in u])
            self.assertNotIn("www.gutenberg.org", source.source_hosts())
        with env(LR_ALLOW_WWW="1"):
            urls = source.mirror_urls(12345, BOOK["text_urls"])
            self.assertEqual(urls[-1], "https://www.gutenberg.org/cache/epub/12345/pg12345.txt")
            self.assertTrue(all("gutenberg.org/" not in u or "pglaf" in u for u in urls[:-3]))          # every mirror address comes before the main site
            self.assertIn("www.gutenberg.org", source.source_hosts())

    def test_added_mirrors_must_be_https_and_can_name_their_layout(self):
        with env(LR_MIRROR_BASES="https://m.example.org/pg, http://insecure.example/x, epub:https://e.example.net/gen/, https://user:pw@bad.example/x, ftp://f.example/y"):
            added = [m for m in source.verified_mirrors() if m not in source.MIRRORS]
        self.assertEqual([(m.base, m.layout) for m in added], [("https://m.example.org/pg", "tree"), ("https://e.example.net/gen", "epub")])
        with env(LR_MIRROR_BASES="epub:https://e.example.net/gen"):
            self.assertIn("https://e.example.net/gen/12345/pg12345.txt", source.mirror_urls(12345))
            self.assertTrue(source.trusted_url("https://e.example.net/gen/12345/pg12345.txt"))
        with env():
            self.assertFalse(source.trusted_url("https://e.example.net/gen/12345/pg12345.txt"))         # not verified, not trusted


def urlparse_host(url):
    return source._host(url)


class FetchFlowTests(unittest.TestCase):
    def run_fetch(self, behaviour, health=None, book=BOOK):
        tried = []
        def dl(url, gid, **kw):
            tried.append(url)
            return behaviour(url)
        try:
            text = source.fetch_clean_text(book, downloader=dl, health=health)
        except source.SourceError as exc:
            return tried, exc
        return tried, text

    def test_a_healthy_first_mirror_serves_the_book_and_gutenberg_is_never_contacted(self):
        with env():
            tried, text = self.run_fetch(lambda url: TEXT)
        self.assertEqual(tried, ["https://gutenberg.pglaf.org/cache/epub/12345/pg12345.txt"])
        self.assertGreater(len(text), 500)

    def test_failover_goes_mirror_to_mirror_and_skips_a_host_that_just_failed(self):
        def behaviour(url):
            if "pglaf" in url:
                raise source.TransientSourceError("timed out")
            return TEXT
        with env():
            tried, text = self.run_fetch(behaviour)
        self.assertEqual(tried, ["https://gutenberg.pglaf.org/cache/epub/12345/pg12345.txt", "https://mirror.cs.odu.edu/gutenberg-epub/12345/pg12345.txt"])
        def odu_down(url):
            if "odu" in url or "pglaf" in url:
                raise source.TransientSourceError("HTTP 503")
            return TEXT
        with env():
            tried, error = self.run_fetch(odu_down)
        self.assertEqual(len(tried), 2)                      # one attempt per failing host: the other ODU addresses were not waited for
        self.assertIsInstance(error, source.TransientSourceError)

    def test_a_missing_book_tries_the_tree_too_and_only_then_is_called_missing(self):
        def behaviour(url):
            raise source.PermanentSourceError("HTTP 404")
        with env():
            tried, error = self.run_fetch(behaviour)
        self.assertEqual(len(tried), 5)                      # epub copies, then the digit-tree names
        self.assertIsInstance(error, source.PermanentSourceError)
        self.assertTrue(all("www." not in u for u in tried))

    def test_the_main_site_is_tried_last_and_only_when_configured(self):
        def behaviour(url):
            if "gutenberg.org/cache/epub" in url and ("www." in url or "dev." in url):
                return TEXT
            raise source.PermanentSourceError("HTTP 404")
        with env():
            tried, error = self.run_fetch(behaviour)
            self.assertIsInstance(error, source.PermanentSourceError)
            self.assertFalse([u for u in tried if "www." in u or "dev." in u])
        with env(LR_ALLOW_WWW="1"):
            tried, text = self.run_fetch(behaviour)
            self.assertGreater(len(text), 500)
            self.assertEqual(tried[-1].split("/")[2], "dev.gutenberg.org")          # the catalogue's own address, after all five mirror addresses
            self.assertEqual(len(tried), 6)

    def test_the_fastest_healthy_mirror_goes_first_and_unmeasured_ones_are_tried_once(self):
        health = source.SourceHealth()
        with env():
            urls = source.mirror_urls(12345)
            self.assertEqual(health.fastest_first(urls), urls)                                # nothing measured: registry order
            health.note_speed("gutenberg.pglaf.org", 800_000, 4.0)                            # 200 kB/s (a far mirror)
            ordered = health.fastest_first(urls)
            self.assertEqual(source._host(ordered[0]), "mirror.cs.odu.edu")                   # ODU is unmeasured: measure it once
            health.note_speed("mirror.cs.odu.edu", 800_000, 0.5)                              # 1.6 MB/s
            ordered = health.fastest_first(urls)
            self.assertEqual([source._host(u) for u in ordered][:1], ["mirror.cs.odu.edu"])
            self.assertEqual(ordered[0], "https://mirror.cs.odu.edu/gutenberg-epub/12345/pg12345.txt")   # inside a host the order is kept
            self.assertEqual(source._host(ordered[-1]), "gutenberg.pglaf.org")
        for _ in range(10):
            health.note_speed("mirror.cs.odu.edu", 800_000, 80.0)                             # ODU slows down for a while: the smoothed speed follows
        with env():
            self.assertEqual(source._host(health.fastest_first(source.mirror_urls(12345))[0]), "gutenberg.pglaf.org")

    def test_real_downloads_teach_the_health_record_which_mirror_is_fast(self):
        health = source.SourceHealth()
        with env():
            tried, text = self.run_fetch(lambda url: TEXT, health=health)
        self.assertIn("gutenberg.pglaf.org", health._rates)

    def test_a_resting_mirror_is_skipped_at_once_and_all_resting_asks_to_wait(self):
        health = source.SourceHealth()
        for _ in range(3):
            health.fail("gutenberg.pglaf.org")                                                # three failures: rested
        with env():
            tried, text = self.run_fetch(lambda url: TEXT, health=health)
            self.assertEqual(tried, ["https://mirror.cs.odu.edu/gutenberg-epub/12345/pg12345.txt"])
            for _ in range(3):
                health.fail("mirror.cs.odu.edu")
            tried, error = self.run_fetch(lambda url: TEXT, health=health)
        self.assertEqual(tried, [])
        self.assertIsInstance(error, source.SourceResting)

    def test_a_book_does_not_keep_a_worker_past_its_budget(self):
        def behaviour(url):
            raise source.TransientSourceError("slow")
        with env(), mock.patch.object(source, "FETCH_BUDGET", -1):
            tried, error = self.run_fetch(behaviour)
        self.assertEqual(len(tried), 1)                      # one failure, then it stops trying more mirrors; the book is retried later
        self.assertIsInstance(error, source.TransientSourceError)


if __name__ == "__main__":
    unittest.main()


class CheckToolTests(unittest.TestCase):
    def test_the_check_tool_reports_each_address_and_fails_only_when_nothing_served(self):
        import importlib.util
        import io
        from contextlib import redirect_stdout
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("check_mirrors", Path(__file__).resolve().parent.parent / "tools/check_mirrors.py")
        tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
        def serving(url, gid, **kw):
            if "pglaf" in url:
                return TEXT
            raise source.PermanentSourceError("HTTP 404")
        with env(), mock.patch.object(source, "download", serving), mock.patch.object(tool.time, "sleep"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tool.main(["1342"]), 0)
        self.assertIn("OK ", out.getvalue()); self.assertIn("MISS", out.getvalue()); self.assertIn("gutenberg.pglaf.org", out.getvalue().splitlines()[-1])
        def nothing(url, gid, **kw):
            raise source.TransientSourceError("timed out")
        with env(), mock.patch.object(source, "download", nothing), mock.patch.object(tool.time, "sleep"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(tool.main(["1342"]), 1)
        self.assertIn("FAIL", out.getvalue())
