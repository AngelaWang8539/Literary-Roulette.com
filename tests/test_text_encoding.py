"""A Chinese book arrived as clean-looking garbage (Greek letters among rare characters) because Big5 was read as GBK. These tests reproduce that,
prove the right encoding is chosen, and prove that a wrongly decoded text can neither be published nor stay on the shelf."""
import random
import unittest

from opencc import OpenCC

import prep
import segment
import source
from tests import test_core as core
from tests.test_reliability import ReliabilityBase

SAMPLES = {
    "classical": "子曰：学而时习之，不亦说乎？有朋自远方来，不亦乐乎？人不知而不愠，不亦君子乎？有子曰：其为人也孝弟，而好犯上者，鲜矣；不好犯上，而好作乱者，未之有也。君子务本，本立而道生。孝弟也者，其为仁之本与！子曰：巧言令色，鲜矣仁！曾子曰：吾日三省吾身：为人谋而不忠乎？与朋友交而不信乎？传不习乎？",
    "novel": "话说天下大势，分久必合，合久必分。周末七国分争，并入于秦。及秦灭之后，楚、汉分争，又并入于汉。汉朝自高祖斩白蛇而起义，一统天下，后来光武中兴，传至献帝，遂分为三国。推其致乱之由，殆始于桓、灵二帝。桓帝禁锢善类，崇信宦官。及桓帝崩，灵帝即位，大将军窦武、太傅陈蕃，共相辅佐。",
    "modern": "春天来了，河边的柳树抽出了新芽，孩子们在田野里放风筝。我坐在门前，看着远处的山，心里想着很多事情。母亲从屋里走出来，笑着对我说，今天的天气真好，你为什么不去外面走走呢？我没有回答，只是点了点头，站起身来，沿着那条熟悉的小路慢慢地走了出去。",
    "daodejing": "道可道，非常道。名可名，非常名。无名天地之始，有名万物之母。故常无欲，以观其妙；常有欲，以观其徼。此两者，同出而异名，同谓之玄。玄之又玄，众妙之门。天下皆知美之为美，斯恶已；皆知善之为善，斯不善已。故有无相生，难易相成，长短相形，高下相倾，音声相和，前后相随。",
}
TRADITIONAL = {name: OpenCC("s2tw").convert(text) for name, text in SAMPLES.items()}      # the Taiwan standard: every character exists in Big5


class DecodeTests(unittest.TestCase):
    def test_the_right_legacy_encoding_is_chosen_for_simplified_and_traditional_files(self):
        for name in SAMPLES:
            with self.subTest(name=name):
                self.assertEqual(source.decode_bytes(SAMPLES[name].encode("gb18030"), language="zh"), SAMPLES[name])
                self.assertEqual(source.decode_bytes(TRADITIONAL[name].encode("big5hkscs"), language="zh"), TRADITIONAL[name])
                self.assertEqual(source.decode_bytes(TRADITIONAL[name].encode("big5"), language="zh"), TRADITIONAL[name])

    def test_utf16_with_a_byte_order_mark_is_understood(self):
        self.assertEqual(source.decode_bytes(SAMPLES["novel"].encode("utf-16"), language="zh"), SAMPLES["novel"])

    def test_the_wrong_encoding_is_exactly_the_bug_and_it_scores_as_garbage(self):
        for name in SAMPLES:
            with self.subTest(name=name):
                right = source.hanzi_plausibility(TRADITIONAL[name].replace("，", "") * 1)
                garbage = TRADITIONAL[name].encode("big5hkscs").decode("gb18030", errors="replace")      # what readers saw: Greek letters among rare characters
                bad = source.hanzi_plausibility(garbage * 2)
                self.assertGreater(right or 0, 0.3)
                self.assertLess(bad or 0, source.MIN_HANZI_SHARE)

    def test_older_western_books_are_not_turned_into_chinese(self):
        french = "Le café était très bon, où l’été dernier nous avons mangé des œufs — « quelle journée ! »"
        self.assertEqual(source.decode_bytes(french.encode("cp1252"), language="fr"), french)
        latin = "Le café était très bon, où l'été dernier, déjà très tôt."
        self.assertEqual(source.decode_bytes(latin.encode("latin-1"), language="fr"), latin)       # Big5 would have read the accents as Chinese


class ReadableProblemTests(unittest.TestCase):
    def test_real_chinese_passes_in_both_scripts_and_a_short_snippet_is_not_judged(self):
        for name in SAMPLES:
            self.assertIsNone(source.readable_problem(SAMPLES[name] * 3, "zh"), name)
            self.assertIsNone(source.readable_problem(TRADITIONAL[name] * 3, "zh"), name)
        self.assertIsNone(source.readable_problem("一二三", "zh"))

    def test_chinese_read_with_the_wrong_encoding_is_refused(self):
        for name in SAMPLES:
            for wrong in ("big5hkscs", "gb18030"):
                simple_or_trad = SAMPLES[name].encode("gb18030") if wrong == "big5hkscs" else TRADITIONAL[name].encode("big5hkscs")
                garbage = simple_or_trad.decode(wrong, errors="replace") * 3
                self.assertTrue(source.readable_problem(garbage, "zh"), (name, wrong))           # refused, whichever symptom is noticed first
            clean = SAMPLES[name].encode("gb18030").decode("big5hkscs", errors="ignore") * 3     # no broken characters at all: only the readability test can catch it
            self.assertIn("wrong text encoding", source.readable_problem(clean, "zh") or "", name)

    def test_western_texts_are_judged_too(self):
        text = "It was the best of times, it was the worst of times. " * 20
        self.assertIsNone(source.readable_problem(text, "en"))
        french = ("Il était une fois un café où l’été était très doux. " * 20)
        self.assertIsNone(source.readable_problem(french, "fr"))
        self.assertTrue(source.readable_problem(french.encode("utf-8").decode("latin-1"), "fr"))              # "Ã©tait": UTF-8 read as Latin-1
        self.assertTrue(source.readable_problem("Hello " * 50 + SAMPLES["novel"], "en"))                       # Chinese inside an English book
        self.assertTrue(source.readable_problem("broken \ufffd text " * 30, "en"))


class PipelineTests(ReliabilityBase):
    def zh_record(self, seed=3):
        return self.rt.universe.random_candidates("zh", 1, random.Random(seed))[0]

    def test_a_wrongly_decoded_book_is_never_published_and_is_marked_failed(self):
        w, record = self.rt.worker, self.zh_record()
        garbage = (SAMPLES["novel"].encode("gb18030").decode("big5hkscs", errors="replace") + "\n\n") * 12
        w._fetch = lambda book: garbage
        w.enqueue(prep.COLD, "zh", record, 0); w.run_pending()
        self.assertFalse(self.rt.shelf.has("zh", record["id"]))
        self.assertTrue(any("not published" in str(v) for v in w._failed.values()))
        self.assertEqual(self.rt.registry.get(record["id"])["text_status"], "failed")           # never drawn again

    def test_a_big5_download_goes_all_the_way_to_readable_simplified_passages(self):
        w, record = self.rt.worker, self.zh_record(4)
        raw = ((TRADITIONAL["novel"] + "\n\n") * 14).encode("big5hkscs")
        w._fetch = lambda book: source.fetch_clean_text({**book, "language": "zh", "text_urls": ["https://www.gutenberg.org/a.txt"]},
                                                        downloader=lambda url, gid, **kw: raw)
        w.enqueue(prep.COLD, "zh", record, 0); w.run_pending()
        self.assertTrue(self.rt.shelf.has("zh", record["id"]))
        passage = self.rt.shelf.read_passage("zh", record["id"], 0)
        self.assertGreater(source.hanzi_plausibility(passage), 0.3)
        self.assertIn("话说天下大势", self.rt.shelf.read_passage("zh", record["id"], 0) + self.rt.shelf.read_passage("zh", record["id"], 1))      # converted to simplified

    def test_the_audit_retires_a_garbled_book_that_is_already_on_the_shelf_and_keeps_the_good_ones(self):
        w = self.rt.worker
        good, bad = self.zh_record(5), self.zh_record(6)
        w.enqueue(prep.COLD, "zh", good, 0); w.run_pending()
        garbage = (SAMPLES["novel"].encode("gb18030").decode("big5hkscs", errors="replace") + "\n\n") * 12
        passages = segment.split(garbage, "zh")
        self.assertTrue(passages)
        self.rt.shelf.publish("zh", bad["id"], passages, edition_key=prep.edition_key_for(bad), content_hash="x",
                              segment_version=segment.segment_version("zh"), external=True, book=bad)          # published by an older version
        self.assertTrue(self.rt.shelf.has("zh", bad["id"]))
        with self.assertLogs("literary_roulette.prep", "WARNING"):
            w.audit_shelf(per_tick=50)
        self.assertFalse(self.rt.shelf.has("zh", bad["id"]))
        self.assertTrue(self.rt.shelf.has("zh", good["id"]))
        self.assertEqual(self.rt.registry.get(bad["id"])["text_status"], "failed")


if __name__ == "__main__":
    unittest.main()
