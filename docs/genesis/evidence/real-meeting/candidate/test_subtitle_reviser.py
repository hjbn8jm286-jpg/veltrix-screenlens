"""Unit tests for subtitle_reviser (standard library only)."""

import random
import unittest

from subtitle_reviser import Caption, SubtitleReviser


class SubtitleReviserTest(unittest.TestCase):
    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def assert_monotonic(self, captions):
        previous_end = None
        for caption in captions:
            self.assertIsInstance(caption, Caption)
            self.assertLess(caption.start_ms, caption.end_ms)
            if previous_end is not None:
                self.assertGreaterEqual(caption.start_ms, previous_end)
            previous_end = caption.end_ms

    # ------------------------------------------------------------------
    # duplicates / revisions
    # ------------------------------------------------------------------
    def test_duplicate_feed_is_idempotent_before_flush(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.flush(), [Caption(1, "你好", 0, 500)])
        self.assertEqual(reviser.flush(), [])

    def test_duplicate_after_flush_is_dropped(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "你好", 0, 500)]
        )
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.flush(), [])

    def test_prefix_revision_is_not_concatenated(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(1, "我们开始", 0, 900), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "我们开始", 0, 900)]
        )

    def test_adjacent_strict_prefix_revision(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(1, "我们开始", 600, 900), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "我们开始", 0, 900)]
        )

    def test_prefix_revision_across_a_gap(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 500), [])
        self.assertEqual(reviser.feed(1, "我们开始", 800, 1200), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "我们开始", 0, 1200)]
        )

    def test_same_interval_correction_replaces_text(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(2, "我们开始吧", 1000, 1800), [])
        self.assertEqual(reviser.feed(2, "我们先开始", 1000, 1800), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "我们先开始", 1000, 1800)]
        )

    def test_partial_overlap_correction_takes_union(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(2, "我们开始吧", 1000, 1800), [])
        self.assertEqual(reviser.feed(2, "我们先开始", 1500, 2000), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "我们先开始", 1000, 2000)]
        )

    def test_revision_keeps_first_seq(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(7, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(8, "我们开始", 0, 900), [])
        self.assertEqual(
            reviser.flush(), [Caption(7, "我们开始", 0, 900)]
        )

    def test_adjacent_equal_text_is_a_new_sentence(self):
        # Real repeated speech must not be de-duplicated merely on text.
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "好的", 0, 500), [])
        self.assertEqual(
            reviser.feed(1, "好的", 500, 1000),
            [Caption(1, "好的", 0, 500)],
        )
        self.assertEqual(
            reviser.flush(), [Caption(1, "好的", 500, 1000)]
        )

    def test_adjacent_non_prefix_is_a_new_sentence(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(
            reviser.feed(1, "再见", 500, 1000),
            [Caption(1, "你好", 0, 500)],
        )
        self.assertEqual(
            reviser.flush(), [Caption(1, "再见", 500, 1000)]
        )

    # ------------------------------------------------------------------
    # whitespace / empty state
    # ------------------------------------------------------------------
    def test_blank_text_does_not_change_pending(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "保留", 0, 1000), [])
        self.assertEqual(reviser.feed(1, "   \t\n ", 1000, 2000), [])
        self.assertEqual(reviser.feed(1, "", 1000, 2000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "保留", 0, 1000)]
        )

    def test_blank_text_without_pending(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(3, " \u3000 ", 0, 100), [])
        self.assertEqual(reviser.flush(), [])

    def test_flush_without_pending_twice(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.flush(), [])
        self.assertEqual(reviser.flush(), [])

    def test_whitespace_is_trimmed_and_collapsed(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "  你好 \t 世界  ", 0, 1000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "你好 世界", 0, 1000)]
        )

    def test_duplicate_uses_normalized_text(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "你好  世界", 0, 1000), [])
        self.assertEqual(reviser.feed(1, " 你好 世界 ", 0, 1000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "你好 世界", 0, 1000)]
        )

    # ------------------------------------------------------------------
    # late / committed protection
    # ------------------------------------------------------------------
    def test_late_fragment_over_committed_time_is_dropped(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "第一句", 0, 1000), [])
        self.assertEqual(
            reviser.feed(2, "第二句", 1000, 2000),
            [Caption(1, "第一句", 0, 1000)],
        )
        self.assertEqual(reviser.feed(1, "第一句改", 500, 1500), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "第二句", 1000, 2000)]
        )

    def test_late_prefix_continuation_is_clamped_not_rewritten(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "A", 0, 1000), [])
        self.assertEqual(
            reviser.feed(2, "B", 1000, 2000),
            [Caption(1, "A", 0, 1000)],
        )
        self.assertEqual(reviser.feed(2, "B扩展", 900, 2200), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "B扩展", 1000, 2200)]
        )

    def test_late_fragment_fully_inside_committed_time(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "A", 0, 1000), [])
        self.assertEqual(
            reviser.feed(2, "B", 1000, 2000),
            [Caption(1, "A", 0, 1000)],
        )
        self.assertEqual(reviser.feed(2, "B", 900, 950), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "B", 1000, 2000)]
        )

    def test_overlap_with_committed_and_pending_non_prefix_dropped(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "A", 0, 1000), [])
        self.assertEqual(
            reviser.feed(2, "B", 1000, 3000),
            [Caption(1, "A", 0, 1000)],
        )
        self.assertEqual(reviser.feed(3, "X", 900, 1500), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "B", 1000, 3000)]
        )

    # ------------------------------------------------------------------
    # multi-sentence ordering
    # ------------------------------------------------------------------
    def test_three_sentences_keep_order_and_first_seq(self):
        reviser = SubtitleReviser()
        emitted = []
        emitted.extend(reviser.feed(10, "第一句", 0, 500))
        emitted.extend(reviser.feed(11, "第二句", 500, 1000))
        emitted.extend(reviser.feed(12, "第三句", 1000, 1500))
        emitted.extend(reviser.flush())
        expected = [
            Caption(10, "第一句", 0, 500),
            Caption(11, "第二句", 500, 1000),
            Caption(12, "第三句", 1000, 1500),
        ]
        self.assertEqual(emitted, expected)
        self.assert_monotonic(emitted)

    def test_multi_sentence_output_is_monotonic_and_non_overlapping(self):
        reviser = SubtitleReviser(max_line_chars=20)
        emitted = []
        emitted.extend(reviser.feed(1, "句子一", 0, 700))
        emitted.extend(reviser.feed(2, "句子二", 700, 1300))
        emitted.extend(reviser.feed(3, "句子三", 1400, 2100))
        emitted.extend(reviser.flush())
        self.assertEqual([c.text for c in emitted], ["句子一", "句子二", "句子三"])
        self.assertEqual([c.seq for c in emitted], [1, 2, 3])
        self.assert_monotonic(emitted)

    # ------------------------------------------------------------------
    # splitting
    # ------------------------------------------------------------------
    def test_exact_limit_is_not_split(self):
        reviser = SubtitleReviser(max_line_chars=5)
        self.assertEqual(reviser.feed(1, "abcde", 0, 1000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "abcde", 0, 1000)]
        )

    def test_long_text_split_properties(self):
        reviser = SubtitleReviser(max_line_chars=5)
        text = "abcdefghijkl"  # 12 chars -> 3 segments of 4
        self.assertEqual(reviser.feed(4, text, 0, 1200), [])
        captions = reviser.flush()
        self.assertEqual(len(captions), 3)
        self.assertEqual("".join(c.text for c in captions), text)
        self.assertTrue(all(len(c.text) <= 5 for c in captions))
        self.assertEqual(captions[0].start_ms, 0)
        self.assertEqual(captions[-1].end_ms, 1200)
        self.assertEqual(captions[0].seq, 4)
        self.assertEqual([c.seq for c in captions], [4, 4, 4])
        for left, right in zip(captions, captions[1:]):
            self.assertEqual(left.end_ms, right.start_ms)
            self.assertLess(left.start_ms, left.end_ms)
            self.assertLess(right.start_ms, right.end_ms)
            self.assertGreaterEqual(right.start_ms - left.end_ms, 0)
        self.assert_monotonic(captions)

    def test_split_minimum_one_ms_per_segment(self):
        reviser = SubtitleReviser(max_line_chars=1)
        self.assertEqual(reviser.feed(1, "abc", 0, 3), [])
        captions = reviser.flush()
        self.assertEqual(
            captions,
            [
                Caption(1, "a", 0, 1),
                Caption(1, "b", 1, 2),
                Caption(1, "c", 2, 3),
            ],
        )

    def test_split_with_spare_time_keeps_proportions(self):
        reviser = SubtitleReviser(max_line_chars=2)
        self.assertEqual(reviser.feed(1, "abcde", 10, 110), [])
        captions = reviser.flush()
        self.assertEqual(len(captions), 3)
        self.assertEqual(captions[0].start_ms, 10)
        self.assertEqual(captions[-1].end_ms, 110)
        self.assertEqual("".join(c.text for c in captions), "abcde")
        self.assertTrue(all(len(c.text) <= 2 for c in captions))
        self.assert_monotonic(captions)

    def test_short_duration_split_raises_and_keeps_pending(self):
        reviser = SubtitleReviser(max_line_chars=2)
        self.assertEqual(reviser.feed(1, "abcde", 0, 2), [])
        with self.assertRaises(ValueError):
            reviser.flush()
        # Still the same pending sentence: a second flush raises again.
        with self.assertRaises(ValueError):
            reviser.flush()
        # A later revision can lengthen the interval and recover the state.
        self.assertEqual(reviser.feed(1, "abcdef", 0, 4), [])
        captions = reviser.flush()
        self.assertEqual("".join(c.text for c in captions), "abcdef")
        self.assertEqual(captions[0].start_ms, 0)
        self.assertEqual(captions[-1].end_ms, 4)
        self.assertEqual(len(captions), 3)

    def test_new_sentence_splits_previous_pending_before_emitting(self):
        reviser = SubtitleReviser(max_line_chars=4)
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 10), [])
        emitted = reviser.feed(2, "新句", 10, 20)
        self.assertEqual(len(emitted), 2)
        self.assertEqual("".join(c.text for c in emitted), "abcdefgh")
        self.assertEqual(emitted[0].start_ms, 0)
        self.assertEqual(emitted[-1].end_ms, 10)
        self.assert_monotonic(emitted)
        self.assertEqual(
            reviser.flush(), [Caption(2, "新句", 10, 20)]
        )

    def test_split_source_duplicate_after_flush_is_dropped(self):
        reviser = SubtitleReviser(max_line_chars=4)
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 10), [])
        first = reviser.flush()
        self.assertEqual(len(first), 2)
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 10), [])
        self.assertEqual(reviser.flush(), [])

    def test_split_respects_committed_boundary_after_prefix_clamp(self):
        reviser = SubtitleReviser(max_line_chars=3)
        self.assertEqual(reviser.feed(1, "首", 0, 1000), [])
        self.assertEqual(
            reviser.feed(2, "abc", 1000, 1004),
            [Caption(1, "首", 0, 1000)],
        )
        # Late prefix continuation, clamped to 1000, then long text arrives.
        self.assertEqual(reviser.feed(2, "abcdefgh", 900, 2000), [])
        captions = reviser.flush()
        self.assertEqual(captions[0].start_ms, 1000)
        self.assertEqual(captions[-1].end_ms, 2000)
        self.assertEqual("".join(c.text for c in captions), "abcdefgh")
        self.assert_monotonic([Caption(1, "首", 0, 1000)] + captions)

    def test_seeded_random_stream_output_invariants(self):
        rng = random.Random(20240517)

        def check(emitted, out, limit):
            for caption in out:
                self.assertLess(caption.start_ms, caption.end_ms)
                self.assertLessEqual(len(caption.text), limit)
                if emitted:
                    self.assertGreaterEqual(
                        caption.start_ms, emitted[-1].end_ms
                    )
                key = (
                    caption.seq,
                    caption.text,
                    caption.start_ms,
                    caption.end_ms,
                )
                self.assertNotIn(key, seen)
                seen.add(key)
            emitted.extend(out)

        for _ in range(200):
            limit = rng.randint(1, 6)
            reviser = SubtitleReviser(limit)
            emitted = []
            seen = set()
            for _ in range(40):
                seq = rng.randint(0, 3)
                text = "".join(
                    rng.choice("abc ") for _ in range(rng.randint(0, 10))
                )
                start = rng.randint(0, 50)
                end = start + rng.randint(1, 15)
                try:
                    out = reviser.feed(seq, text, start, end)
                except ValueError:
                    out = []
                check(emitted, out, limit)
            for _ in range(2):
                try:
                    out = reviser.flush()
                except ValueError:
                    out = []
                check(emitted, out, limit)

    # ------------------------------------------------------------------
    # validation / atomicity
    # ------------------------------------------------------------------
    def test_invalid_max_line_chars(self):
        for value in (0, -1, True, 2.5, "5"):
            with self.assertRaises(ValueError):
                SubtitleReviser(max_line_chars=value)

    def test_invalid_feed_arguments_do_not_corrupt_pending(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "原始", 0, 1000), [])
        invalid_calls = [
            ("1", "坏", 0, 100),
            (1.0, "坏", 0, 100),
            (True, "坏", 0, 100),
            (1, "坏", -1, 100),
            (1, "坏", 100, 100),
            (1, "坏", 200, 100),
            (1, "坏", "0", 100),
            (1, "坏", 0, None),
            (1, 123, 0, 100),
        ]
        for call in invalid_calls:
            with self.assertRaises(ValueError):
                reviser.feed(*call)
        self.assertEqual(
            reviser.flush(), [Caption(1, "原始", 0, 1000)]
        )
        self.assertEqual(reviser.flush(), [])

    def test_duplicate_of_invalid_call_is_not_marked_seen(self):
        reviser = SubtitleReviser()
        with self.assertRaises(ValueError):
            reviser.feed(1, "文本", 100, 100)
        self.assertEqual(reviser.feed(1, "文本", 0, 100), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "文本", 0, 100)]
        )


class ResourceBoundsTest(unittest.TestCase):
    def test_flush_does_not_leave_unbounded_dedupe_cache(self):
        reviser = SubtitleReviser()
        for index in range(5000):
            reviser.feed(
                index, "句%d" % index, index * 1000, index * 1000 + 500
            )
            reviser.flush()
        self.assertLessEqual(len(reviser._seen), 1024)
        self.assertEqual(len(reviser._seen), 0)
        # A replayed committed fragment is still rejected after the cache clear.
        self.assertEqual(reviser.feed(0, "句0", 0, 500), [])
        self.assertEqual(reviser.flush(), [])

    def test_single_sentence_revision_cache_is_capped(self):
        reviser = SubtitleReviser()
        for end_ms in range(1, 5001):
            reviser.feed(1, "a", 0, end_ms)
        self.assertLessEqual(len(reviser._seen), 1024)
        self.assertEqual(
            reviser.flush(), [Caption(1, "a", 0, 5000)]
        )
        self.assertEqual(len(reviser._seen), 0)

    def test_recent_duplicate_survives_lru_eviction(self):
        reviser = SubtitleReviser()
        for end_ms in range(1, 2001):
            reviser.feed(1, "a", 0, end_ms)
        self.assertEqual(reviser.feed(1, "a", 0, 2000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "a", 0, 2000)]
        )

    def test_exception_paths_do_not_grow_cache(self):
        reviser = SubtitleReviser(max_line_chars=2)
        reviser.feed(1, "abcde", 0, 2)
        baseline = len(reviser._seen)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.feed(2, "x", 2, 3)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.feed("bad", "x", 0, 1)
        self.assertEqual(len(reviser._seen), baseline)
        with self.assertRaises(ValueError):
            reviser.flush()


if __name__ == "__main__":
    unittest.main()
