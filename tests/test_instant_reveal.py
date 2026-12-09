"""Reveal is instant because the book's card travels with every ticket. These tests guard that the card is the SAME card the
reveal route gives, that clicking Reveal is still counted, and that nothing but the card names the book."""
import json
import random
import unittest
from unittest import mock

import app as app_module
import prep
from tests import test_core as core
from tests.test_reliability import LANGS, ReliabilityBase


class InstantRevealTests(ReliabilityBase):
    def ready_ticket(self, language, seed=1):
        record = self.rt.universe.random_candidates(language, 1, random.Random(seed))[0]
        self.rt.worker.enqueue(prep.COLD, language, record, 0)
        self.rt.worker.run_pending()
        handle = self.rt.catalogues[language].book_token(record["id"])
        res = self.client.post("/api/draw/poll", json={"language": language, "handles": [handle]}).get_json()
        return res["results"][0]["ticket"] if res["results"][0]["state"] == "ready" else self.ticket_from_draw(language, record)

    def ticket_from_draw(self, language, record):
        self.rt.worker._breaker_until = 0
        for seed in range(200):                                                    # a draw that happens to land on the prepared book
            res = self.client.post("/api/draw", json={"language": language, "count": 5, "seen": []}).get_json()
            for t in res["tickets"]:
                if t["book_token"] == self.rt.catalogues[language].book_token(record["id"]):
                    return t
        self.fail("the prepared book was never drawn")

    def reveal(self, ticket, language):
        return self.client.post("/api/book/reveal", json={"language": language, "book_token": ticket["book_token"], "ticket": ticket["ticket"]}).get_json()["book"]

    def test_the_card_in_every_ticket_is_exactly_what_the_reveal_route_returns_in_every_language(self):
        for language in LANGS:
            with self.subTest(language=language):
                ticket = self.ready_ticket(language)
                self.assertTrue(ticket["card"]["title"])
                self.assertEqual(ticket["card"], self.reveal(ticket, language))
                again = self.client.post("/api/passage/another", json={"language": language, "book_token": ticket["book_token"], "ticket": ticket["ticket"], "seen": [ticket["token"]]}).get_json()
                if again.get("ok"):                                                # another passage of the same book carries the same kind of card
                    self.assertEqual(again["card"]["title"], ticket["card"]["title"])

    def test_the_card_carries_the_popularity_badge_too(self):
        record = self.rt.universe.random_candidates("en", 1, random.Random(2))[0]
        self.rt.worker.enqueue(prep.COLD, "en", record, 0); self.rt.worker.run_pending()
        ids = [record["gutenberg_id"]] + list(range(5000, 5099))
        self.rt.popularity.refresh(opener=lambda req, timeout: core.SourceTests.Resp(core.top_page(ids).encode(), "text/html"))
        ticket = self.ticket_from_draw("en", record)
        self.assertEqual(ticket["card"]["popularity"]["tier"], "jackpot")
        self.assertEqual(ticket["card"], self.reveal(ticket, "en"))

    def test_nothing_but_the_card_names_the_book(self):
        ticket = self.ready_ticket("en")
        title = ticket["card"]["title"]
        rest = json.dumps({k: v for k, v in ticket.items() if k != "card"})
        self.assertNotIn(title, rest)

    def test_the_click_is_counted_through_the_event_route_exactly_like_the_reveal_route(self):
        ticket = self.ready_ticket("en")
        body = {"language": "en", "book_token": ticket["book_token"], "ticket": ticket["ticket"]}
        with mock.patch.object(app_module.analytics, "log_event") as log, mock.patch.object(self.rt.shelf, "note_interest") as interest:
            self.assertTrue(self.client.post("/api/book/reveal", json=body).get_json()["ok"])
            via_route = (log.call_args_list[-1].args[1:4], interest.call_args_list[-1].args)
            log.reset_mock(); interest.reset_mock()
            self.assertTrue(self.client.post("/api/event", json={**body, "event": "book_revealed"}).get_json()["ok"])
            via_event = (log.call_args_list[-1].args[1:4], interest.call_args_list[-1].args)
        self.assertEqual(via_event, via_route)                                     # same event name, book, passage and interest signal
        self.assertEqual(via_event[0][0], "book_revealed"); self.assertEqual(via_event[1][2], "reveal")
        self.assertFalse(self.client.post("/api/event", json={**body, "event": "book_exploded"}).get_json()["ok"])


if __name__ == "__main__":
    unittest.main()
