"""Integrated random pool and instant-reading reliability: full-catalogue randomness, 30-book waves, progressive publication, queue priority,
cross-user deduplication, concurrent readers, exhausted fallback, and source timeouts / 503 outages, in English, French and Chinese.
Run with the rest:  python -m unittest discover -s tests -t . -v"""
import os
import random
import threading
import time
import unittest
import urllib.error
from email.message import Message

import prep
import source
from tests import test_core as core
from tests.fixtures import fake_gutenberg

LANGS = ("en", "fr", "zh")
ZH = "的一是不了人我在有他这中大来上国个到说们为子和你地出道也时年得就那要下以生会自着去之过家学对可" * 2 + "灯塔果园大理石低语铜河流空心荆棘罗盘天鹅绒港口余烬炉渣草地石英锚丝带马鞍冬日台灯银钟花园窗信影"     # real Chinese is mostly common characters


def zh_text(seed, paragraphs=45):
    rng = random.Random(seed)
    return "\n\n".join("".join(rng.choice(ZH) for _ in range(rng.randint(160, 420))) + "。" for _ in range(paragraphs))


class ReliabilityBase(core.OceanBase):
    """Gutenberg stand-in for all three languages; waves of 30 and a 100-book target, like production."""
    SETTINGS = dict(min_interval=0, wave_size=30, library_target=100)

    def setUp(self):
        before = os.environ.get("LR_RATE_API")
        os.environ["LR_RATE_API"] = "0"                      # one test client stands in for many readers: the per-visitor limiter would throttle the test itself
        self.addCleanup(lambda: os.environ.pop("LR_RATE_API", None) if before is None else os.environ.__setitem__("LR_RATE_API", before))
        super().setUp()
        self.fetched_by = []
        self.rt.worker._fetch = self.fetch

    def fetch(self, book):
        language, gid = book["id"].split("-")[1], int(book["gutenberg_id"])
        self.fetched_by.append((language, gid))
        if language == "zh":
            return zh_text(gid)
        return source.clean_for_language(fake_gutenberg(book["title"], seed=gid, paragraphs=60, language="French" if language == "fr" else "English"), language)

    def prepare_lake(self, language, n, seed=0):
        w = self.rt.worker
        for record in self.rt.universe.random_candidates(language, n, random.Random(seed)):
            w.enqueue(prep.COLD, language, record, 0)
        w.run_pending()
        return len(self.rt.lake(language))

    def draw(self, client, language, **body):
        return client.post("/api/draw", json={"language": language, **body})


class RandomnessTests(ReliabilityBase):
    def test_every_draw_is_a_uniform_pick_from_the_whole_catalogue_in_every_language(self):
        self.rt.worker.settings.queue_cap = 10 ** 6
        for language in LANGS:
            with self.subTest(language=language):
                self.prepare_lake(language, 5, seed=1)                        # a small prepared shelf must NOT narrow the draw
                numbers, total = [], self.rt.universe.count(language)
                for _ in range(150):
                    res = self.draw(self.client, language, count=5).get_json()
                    self.assertTrue(res["ok"]); self.assertIsNone(res["fallback"]); self.assertEqual(res["shed"], 0)
                    numbers += [p["draw_number"] for p in res["pending"]]
                picked = numbers
                self.assertGreater(len(picked), 400)                          # almost every pick was a fresh book, not a prepared one
                bins = [0] * 4
                for n in picked:
                    bins[min(3, (n - 1) * 4 // total)] += 1
                expected = len(picked) / 4
                self.assertTrue(all(0.65 * expected < b < 1.35 * expected for b in bins), (language, bins))
                if total <= 100:
                    self.assertGreaterEqual(len(set(picked)), total - len(self.rt.lake(language)))     # every book still to be prepared is reachable

    def test_the_original_pick_is_kept_while_its_text_is_prepared(self):
        for language in LANGS:
            with self.subTest(language=language):
                self.prepare_lake(language, 6, seed=2)
                res = self.draw(self.client, language, count=3).get_json()
                self.assertGreaterEqual(len(res["pending"]), 1); self.assertIsNone(res["fallback"])
                handles = [p["handle"] for p in res["pending"]]
                self.rt.worker.run_pending()
                done = self.client.post("/api/draw/poll", json={"language": language, "handles": handles}).get_json()["results"]
                self.assertEqual([r["state"] for r in done], ["ready"] * len(handles))
                self.assertEqual([r["ticket"]["book_token"] for r in done], handles)      # the very book that was drawn, not an easier one


class WaveTests(ReliabilityBase):
    def test_a_wave_is_30_distinct_random_books_per_language_skipping_prepared_queued_failed_and_ineligible(self):
        w, excluded, taken = self.rt.worker, {}, {}
        for i, language in enumerate(LANGS):
            records = self.rt.universe.random_candidates(language, 17, random.Random(40 + i))
            prepared, queued, failed, paused = records[:5], records[5:10], records[10:13], records[13:17]
            for r in prepared:
                w.enqueue(prep.COLD, language, r, 0)
            w.run_pending()
            for r in queued:
                w.enqueue(prep.COLD, language, r, prep.BACKGROUND)
            for r in failed:
                w._failed[w.job_key(language, r["id"], prep.edition_key_for(r))] = {"permanent": True, "book": r["id"], "language": language, "at": 1}
            for r in paused:
                self.rt.registry.set_pool_status(r["id"], "paused", "test")
            excluded[language] = {r["id"] for r in records}
            taken[language] = set(w._jobs)
        self.rt.universe.reload()
        before = set(w._jobs)
        self.assertGreater(w.replenish(), 0)
        for language in LANGS:
            with self.subTest(language=language):
                new = [j for k, j in w._jobs.items() if k not in before and j.language == language]
                ids = [j.book["id"] for j in new]
                total = self.rt.universe.count(language)
                self.assertEqual(len(ids), min(30, total - len(excluded[language])))    # exactly one wave: 30 (or what is left of a small catalogue)
                self.assertEqual(len(set(ids)), len(ids))                    # distinct
                self.assertFalse(set(ids) & excluded[language])              # none prepared, queued, failed for good or paused
                self.assertTrue(all(j.priority == prep.BACKGROUND for j in new))
        spread = sorted(j.book["draw_number"] for j in w._jobs.values() if j.language == "en" and j.key not in before)
        self.assertGreater(spread[-1] - spread[0], 400)                        # chosen across the whole catalogue

    def test_waves_are_bounded_and_the_next_one_waits_for_the_last(self):
        w = self.rt.worker
        first = w.replenish()
        self.assertEqual(first, 30 + 30 + 30)                                 # one wave per language (zh has 30 books in all)
        self.assertEqual(w.replenish(), 0)                                    # still on its way: no second wave on top
        self.assertLessEqual(self.rt.worker.store.pending_cold("background"), w.settings.background_cap)
        w.settings.background_cap = 40
        w.run_pending(); w.settings.library_target = 10 ** 6
        self.assertLessEqual(w.replenish(), 40)

    def test_books_go_live_one_by_one_while_the_wave_is_still_preparing(self):
        w = self.rt.worker
        self.prepare_lake("en", 4, seed=3); old = set(self.rt.shelf.external_ids("en"))
        self.assertGreater(w.replenish(), 0)
        live = len(old)
        for step in range(1, 6):
            job = w._next_job(wait=0); w._process(job)
            self.assertTrue(self.rt.shelf.has("en", job.book["id"]))             # usable the moment it is stored
            self.assertEqual(self.rt.ready_book_id("en", job.book), job.book["id"])
            live += 1
            self.assertEqual(len(self.rt.shelf.external_ids("en")), live)
            self.assertGreater(w.pending_cold("en"), 20)                         # the rest of the wave is still waiting
            self.assertTrue(old <= set(self.rt.shelf.external_ids("en")))        # the previous library stays available throughout

    def test_replenishment_starts_before_the_library_runs_out(self):
        w = self.rt.worker
        for _ in range(6):
            w.replenish(); w.run_pending()
        self.assertGreaterEqual(self.rt.worker.ready_eligible("en"), 100)
        self.assertEqual(w.replenish(), 0)
        for bid in list(self.rt.shelf.external_ids("en"))[:40]:                  # 40 books are archived: stock is at 60%, not zero
            self.rt.registry.set_pool_status(bid, "archived", "test")
        self.rt.universe.reload()
        self.assertGreater(w.replenish(), 0)                                    # a new wave is already on its way


class PriorityTests(ReliabilityBase):
    def test_readers_come_before_background_work_and_background_yields_while_a_reader_waits(self):
        w, rng = self.rt.worker, random.Random(8)
        records = self.rt.universe.random_candidates("en", 8, rng)
        for r in records[:6]:
            w.enqueue(prep.COLD, "en", r, prep.BACKGROUND)
        w.enqueue(prep.COLD, "en", records[6], 0)                                # queued LAST, but a reader is waiting
        job = w._next_job(wait=0)
        self.assertEqual(job.book["id"], records[6]["id"])
        self.assertIsNone(w._next_job(wait=0))                                   # the reader is being served: no background job starts
        w._process(job)
        self.assertEqual(w._next_job(wait=0).priority, prep.BACKGROUND)

    def test_background_jobs_never_count_as_reader_waiting_time(self):
        w = self.rt.worker; w.settings.min_interval = 2.0
        w.replenish()
        self.assertGreater(self.rt.worker.store.pending_cold("background"), 80)
        self.assertEqual(w.estimated_wait(), 0)
        self.assertEqual(w.admit_cold(), (True, None))
        res = self.draw(self.client, "en", count=3).get_json()                  # a crowded background queue must not turn readers away
        self.assertEqual((res["shed"], res["fallback"]), (0, None)); self.assertEqual(len(res["pending"]), 3)
        handles = [p["handle"] for p in res["pending"]]
        views = [w.job_view("en", h) for h in handles]
        self.assertEqual([v["ahead"] for v in views], [0, 1, 2])                # only other readers are ahead of a reader

    def test_a_reader_who_wants_a_queued_background_book_moves_it_to_the_front(self):
        w = self.rt.worker; w.replenish()
        job = next(j for j in w._jobs.values() if j.language == "en")
        before = w.store.pending_cold("reader")
        self.assertEqual(w.request_cold("en", job.book), (True, None))
        self.assertEqual(job.priority, 0); self.assertEqual(w.store.pending_cold("reader"), before + 1)   # the shared store knows too

    def test_the_reader_queue_and_the_background_queue_are_both_bounded(self):
        w = self.rt.worker; w.settings.queue_cap, w.settings.background_cap, w.settings.max_cold_wait = 6, 20, 10 ** 6
        for r in self.rt.universe.random_candidates("en", 60, random.Random(5)):
            w.request_cold("en", r); w.queue_in_background("fr", self.rt.universe.random_candidates("fr", 1, random.Random(len(w._jobs)))[0])
        self.assertLessEqual(w.store.pending_cold("reader"), 6)
        self.assertLessEqual(w.store.pending_cold("background"), 20)


class ConcurrencyTests(ReliabilityBase):
    def test_one_cold_book_wanted_by_many_simultaneous_readers_is_prepared_once_in_every_language(self):
        w = self.rt.worker
        for language in LANGS:
            record = self.rt.universe.random_candidates(language, 1, random.Random(6))[0]
            results = []
            threads = [threading.Thread(target=lambda: results.append(w.request_cold(language, record))) for _ in range(40)]
            [t.start() for t in threads]; [t.join() for t in threads]
            self.assertEqual(results, [(True, None)] * 40)
            self.assertEqual(sum(1 for j in w._jobs.values() if j.book["id"] == record["id"]), 1)
            w.run_pending()
            self.assertEqual(self.fetched_by.count((language, record["gutenberg_id"])), 1)

    def test_concurrent_readers_keep_their_own_sequences_and_never_use_up_the_shared_library(self):
        w = self.rt.worker
        for language in LANGS:
            self.prepare_lake(language, 12, seed=9)
        w._breaker_until = time.time() + 600                                    # source down: everyone is served from the shared shelf
        stock = {language: set(self.rt.lake(language)) for language in LANGS}
        histories, errors = {}, []

        def reader(n, language):
            client, seen, order, repeats = self.app.test_client(), [], [], False
            try:
                for _ in range(8):
                    res = self.draw(client, language, count=3, seen=seen[-120:]).get_json()
                    self.assertTrue(res["ok"], res)
                    repeats = repeats or bool(res["fallback"] and res["fallback"].get("repeats"))
                    for t in res["tickets"]:
                        order.append(t["book_token"]); seen.append(t["book_token"])
                histories[(n, language)] = (order, repeats)
            except Exception as exc:                                             # noqa: BLE001 - reported below
                errors.append(repr(exc))

        threads = [threading.Thread(target=reader, args=(n, language)) for language in LANGS for n in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(errors, [])
        for language in LANGS:
            self.assertEqual(set(self.rt.lake(language)), stock[language])           # reading consumed nothing
            orders = [tuple(histories[(n, language)][0]) for n in range(8)]
            self.assertGreater(len(set(orders)), 4)                                  # independent random sequences, not one forced order
            for order, repeats in (histories[(n, language)] for n in range(8)):
                first_pass = order[:len(set(order))]
                self.assertEqual(len(first_pass), len(set(first_pass)))
                self.assertGreater(len(order), 12)                                   # the shelf is small: readers outran it ...
                self.assertTrue(repeats)                                             # ... and were told about repeats


class FallbackTests(ReliabilityBase):
    def starve(self, language):
        """Make the ready shelf for one language genuinely empty (every prepared or starter book paused)."""
        for bid in self.rt.shelf.ids(language):
            self.rt.registry.set_pool_status(bid, "paused", "test")
        self.rt.universe.reload()

    def test_source_unavailable_serves_the_ready_shelf_and_says_so(self):
        for language in LANGS:
            with self.subTest(language=language):
                self.prepare_lake(language, 8, seed=4)
                self.rt.worker._breaker_until = time.time() + 600
                res = self.draw(self.client, language, count=3).get_json()
                self.assertTrue(res["ok"]); self.assertEqual(res["pending"], [])
                fallbacks = [t for t in res["tickets"] if t.get("fallback")]
                self.assertTrue(fallbacks)
                self.assertEqual(res["fallback"]["reason"], "source_paused"); self.assertTrue(res["fallback"]["temporary"])
                self.assertTrue(all(t["fallback_reason"] == "source_paused" and t["text"] for t in fallbacks))
                self.rt.worker._breaker_until = 0

    def test_overloaded_foreground_queue_serves_the_ready_shelf_and_says_so(self):
        w = self.rt.worker
        self.prepare_lake("en", 8, seed=4)
        w.settings.max_cold_wait, w.settings.min_interval = 0.0, 5.0
        for r in self.rt.universe.random_candidates("en", 4, random.Random(77)):
            w.enqueue(prep.COLD, "en", r, 0)
        res = self.draw(self.client, "en", count=3).get_json()
        self.assertEqual(res["fallback"]["reason"], "busy"); self.assertTrue(any(t.get("fallback") for t in res["tickets"]))

    def test_exhausted_inventory_is_a_plain_explained_200_not_a_503_in_every_language(self):
        for language in LANGS:
            with self.subTest(language=language):
                self.starve(language)
                self.rt.worker._breaker_until = time.time() + 600
                res = self.draw(self.client, language, count=3)
                body = res.get_json()
                self.assertEqual(res.status_code, 200)
                self.assertEqual((body["ok"], body["code"]), (False, "busy"))
                self.assertEqual(body["fallback"], {"kind": "exhausted", "reason": "source_paused", "temporary": True})
                self.assertTrue(body["message"]); self.assertGreater(body["retry_after"], 0)
                self.rt.worker._breaker_until = 0

    def test_a_reader_who_met_every_ready_book_gets_repeats_oldest_first_and_is_told(self):
        self.prepare_lake("fr", 6, seed=4)
        ready = [self.rt.catalogues["fr"].book_token(b) for b in self.rt.lake("fr")]
        self.rt.worker._breaker_until = time.time() + 600
        res = self.draw(self.client, "fr", count=3, seen=ready).get_json()           # `ready` is oldest-first
        self.assertTrue(res["ok"]); self.assertTrue(res["fallback"]["repeats"])
        older_half = set(ready[:3])
        self.assertTrue({t["book_token"] for t in res["tickets"]} <= older_half)
        self.assertFalse(res["restarted"])                                           # the reader's whole-catalogue history is NOT wiped


class QuietTopUpTests(ReliabilityBase):
    """The page tops its pouch up in the background (`ahead`). Nobody waits for those books, so they must never crowd out a pick someone
    does wait for, and must never put the ready shelf (with its "very busy" note) in front of a reader."""

    def production_pace(self):
        w = self.rt.worker
        w.settings.min_interval, w.settings.max_cold_wait, w.settings.queue_cap = 2.0, 12.0, 40
        return w

    def test_one_reader_on_a_fresh_server_is_never_shed_by_the_pages_own_top_ups(self):
        for language in LANGS:
            with self.subTest(language=language):
                self.rt.worker.run_pending()                                               # the languages share one queue: start each from an empty one
                w = self.production_pace()
                first = self.draw(self.client, language, count=3).get_json()               # the pick the reader waits for
                self.assertEqual((first.get("shed"), first.get("fallback")), (0, None))
                for _ in range(6):                                                         # a top-up after each passage shown
                    res = self.draw(self.client, language, count=3, ahead=True).get_json()
                    self.assertTrue(res["ok"]); self.assertEqual(res["shed"], 0); self.assertIsNone(res["fallback"])
                    self.assertFalse(any(t.get("fallback") for t in res["tickets"]))
                self.assertLessEqual(w.estimated_wait(), w.settings.max_cold_wait)          # room is left for the next pick the reader waits for
                again = self.draw(self.client, language, count=3).get_json()
                self.assertEqual(again["shed"], 0)                                          # ... and it is admitted, not turned away

    def test_a_busy_top_up_prepares_quietly_and_shows_nothing_in_place_of_the_pick(self):
        w = self.production_pace()
        self.prepare_lake("en", 8, seed=4)
        for r in self.rt.universe.random_candidates("en", 7, random.Random(31)):
            w.enqueue(prep.COLD, "en", r, 0)                                              # seven readers waiting: 14 s of queue
        before = w.store.pending_cold("background")
        res = self.draw(self.client, "en", count=3, ahead=True).get_json()
        self.assertTrue(res["ok"]); self.assertEqual((res["shed"], res["fallback"]), (0, None))
        self.assertFalse(any(t.get("fallback") for t in res["tickets"]))                    # no ready-shelf book in disguise
        self.assertGreater(w.store.pending_cold("background"), before)                      # the skipped picks still grow the library, later

    def test_a_pick_someone_waits_for_still_gets_the_honest_fallback_when_the_queue_is_overloaded(self):
        w = self.production_pace()
        self.prepare_lake("en", 8, seed=4)
        for r in self.rt.universe.random_candidates("en", 8, random.Random(32)):
            w.enqueue(prep.COLD, "en", r, 0)
        res = self.draw(self.client, "en", count=3).get_json()                              # not `ahead`: the reader is waiting now
        self.assertEqual(res["fallback"]["reason"], "busy")


class OutageTests(ReliabilityBase):
    """Timeouts and 503s from the source, through the real download code, per language."""

    def opener(self, kind):
        def open_(req, timeout=None):
            if kind == "timeout":
                raise TimeoutError("timed out")
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", Message(), None)
        return open_

    def outage(self, language, kind):
        w = self.rt.worker
        w.settings.breaker_threshold, w.settings.breaker_seconds, w.settings.max_attempts = 3, 60, 99
        w._fail_streak, w._breaker_until, w._breaker_level = 0, 0.0, 0
        healthy = w._fetch
        self.prepare_lake(language, 6, seed=12)
        library = set(self.rt.lake(language))
        clock = [20_000.0]; w._clock = lambda: clock[0]
        w._fetch = lambda book: source.fetch_clean_text(book, downloader=lambda url, gid, **kw: source.download(url, gid, opener=self.opener(kind)))
        res = self.draw(self.client, language, count=5).get_json()
        original = [p["handle"] for p in res["pending"]]
        self.assertTrue(original)
        w.run_pending()
        self.assertTrue(w.breaker_open())                                          # repeated timeouts / 503s paused downloads
        self.assertEqual(set(self.rt.lake(language)), library)                    # nothing half-prepared was published
        out = self.draw(self.client, language, count=3).get_json()
        self.assertTrue(out["ok"]); self.assertEqual(out["pending"], [])
        self.assertEqual(out["fallback"]["reason"], "source_paused")              # served from the ready shelf, disclosed
        self.assertTrue(out["tickets"] and all(t["text"] for t in out["tickets"]))
        poll = self.client.post("/api/draw/poll", json={"language": language, "handles": original}).get_json()["results"]
        self.assertTrue(all(r["state"] in ("working", "failed") for r in poll))
        clock[0] += 5000; w._fetch = healthy                                       # the source recovers
        self.assertFalse(w.breaker_open())
        w.run_pending()
        self.assertGreater(len(self.rt.lake(language)), len(library))             # the queued original picks were prepared after all
        w._clock = time.time

    def test_english_timeouts_and_503s(self):
        for kind in ("timeout", "503"):
            with self.subTest(kind=kind):
                self.outage("en", kind)

    def test_french_timeouts_and_503s(self):
        for kind in ("timeout", "503"):
            with self.subTest(kind=kind):
                self.outage("fr", kind)

    def test_chinese_timeouts_and_503s(self):
        for kind in ("timeout", "503"):
            with self.subTest(kind=kind):
                self.outage("zh", kind)


if __name__ == "__main__":
    unittest.main()
