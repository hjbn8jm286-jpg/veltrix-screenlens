"""Independent acceptance tests for ``subtitle_reviser`` (Agent C).

Only the Python standard library is used.  These tests are derived from the
acceptance criteria, not from the implementation; no implementation file is
modified.

Run with::

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_review
"""

import dataclasses
import random
import unittest

from subtitle_reviser import Caption, SubtitleReviser


class ReviewTest(unittest.TestCase):
    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def assert_caption_contract(self, captions, previous_end=None):
        """Every emitted caption satisfies the public output contract."""
        last_end = previous_end
        for caption in captions:
            self.assertIsInstance(caption, Caption)
            self.assertLess(caption.start_ms, caption.end_ms)
            if last_end is not None:
                self.assertGreaterEqual(caption.start_ms, last_end)
            last_end = caption.end_ms
        return last_end

    # ------------------------------------------------------------------
    # duplicate fragments
    # ------------------------------------------------------------------
    def test_exact_quadruple_is_idempotent_before_flush(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.feed(1, "  你好  ", 0, 500), [])
        self.assertEqual(reviser.flush(), [Caption(1, "你好", 0, 500)])
        self.assertEqual(reviser.flush(), [])

    def test_exact_quadruple_is_not_reemitted_after_flush(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "你好", 0, 500)
        first = reviser.flush()
        self.assertEqual(len(first), 1)
        self.assertEqual(reviser.feed(1, "你好", 0, 500), [])
        self.assertEqual(reviser.flush(), [])

    def test_text_only_dedup_is_not_used(self):
        # Real repeated speech must survive when the time range differs.
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "好的", 0, 500), [])
        emitted = reviser.feed(1, "好的", 500, 1000)
        self.assertEqual(emitted, [Caption(1, "好的", 0, 500)])
        self.assertEqual(reviser.flush(), [Caption(1, "好的", 500, 1000)])
        self.assertEqual(len(emitted) + 1, 2)

    def test_repeated_equal_text_at_same_time_with_new_seq_is_kept(self):
        # The specification says only an identical (seq,text,start,end) tuple
        # is deduplicated; a different seq is a different fragment.
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "好", 0, 500), [])
        self.assertEqual(reviser.feed(2, "好", 0, 500), [])
        captions = reviser.flush()
        self.assertEqual(len(captions), 1)
        self.assertEqual(captions[0].seq, 1)
        self.assertEqual(captions[0].text, "好")

    # ------------------------------------------------------------------
    # prefix revisions and corrections
    # ------------------------------------------------------------------
    def test_prefix_revision_is_replaced_not_concatenated(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(1, "我们开始", 0, 900), [])
        captions = reviser.flush()
        self.assertEqual(captions, [Caption(1, "我们开始", 0, 900)])
        self.assertNotIn("我们我们开始", captions[0].text)

    def test_prefix_revision_across_an_adjacent_boundary(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(1, "我们开始", 600, 900), [])
        self.assertEqual(reviser.flush(), [Caption(1, "我们开始", 0, 900)])

    def test_prefix_revision_across_a_gap_unions_time(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "我们", 0, 500), [])
        self.assertEqual(reviser.feed(1, "我们开始", 800, 1200), [])
        self.assertEqual(reviser.flush(), [Caption(1, "我们开始", 0, 1200)])

    def test_same_interval_correction_replaces_old_text(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(2, "我们开始吧", 1000, 1800), [])
        self.assertEqual(reviser.feed(2, "我们先开始", 1000, 1800), [])
        captions = reviser.flush()
        self.assertEqual(captions, [Caption(2, "我们先开始", 1000, 1800)])
        self.assertNotIn("吧", captions[0].text)

    def test_partial_overlap_correction_takes_union(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(2, "我们开始吧", 1000, 1800), [])
        self.assertEqual(reviser.feed(2, "我们先开始", 1500, 2000), [])
        self.assertEqual(
            reviser.flush(), [Caption(2, "我们先开始", 1000, 2000)]
        )

    def test_revision_keeps_seq_of_first_fragment(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(7, "我们", 0, 600), [])
        self.assertEqual(reviser.feed(8, "我们开始", 0, 900), [])
        self.assertEqual(reviser.flush(), [Caption(7, "我们开始", 0, 900)])

    # ------------------------------------------------------------------
    # committed captions are immutable, output is monotonic
    # ------------------------------------------------------------------
    def test_late_overlapping_non_prefix_fragment_is_dropped(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "第一句", 0, 1000), [])
        emitted = reviser.feed(2, "第二句", 1000, 2000)
        self.assertEqual(emitted, [Caption(1, "第一句", 0, 1000)])
        self.assertEqual(reviser.feed(1, "第一句改", 500, 1500), [])
        self.assertEqual(reviser.feed(9, "插入", 900, 1500), [])
        self.assertEqual(reviser.flush(), [Caption(2, "第二句", 1000, 2000)])
        self.assert_caption_contract(emitted)

    def test_fragment_inside_committed_interval_is_dropped(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "A", 0, 1000)
        emitted = reviser.feed(2, "B", 1000, 3000)
        self.assertEqual(emitted, [Caption(1, "A", 0, 1000)])
        self.assertEqual(reviser.feed(3, "X", 200, 800), [])
        self.assertEqual(reviser.flush(), [Caption(2, "B", 1000, 3000)])

    def test_late_prefix_continuation_is_clamped_to_committed_end(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "A", 0, 1000)
        self.assertEqual(
            reviser.feed(2, "B", 1000, 2000), [Caption(1, "A", 0, 1000)]
        )
        self.assertEqual(reviser.feed(2, "B扩展", 900, 2200), [])
        captions = reviser.flush()
        self.assertEqual(captions, [Caption(2, "B扩展", 1000, 2200)])
        self.assert_caption_contract([Caption(1, "A", 0, 1000)] + captions)

    def test_committed_caption_object_and_text_are_unchanged(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "原始句", 0, 1000)
        first = reviser.flush()
        snapshot = (first[0].seq, first[0].text, first[0].start_ms, first[0].end_ms)
        reviser.feed(1, "原始句加长", 900, 2000)
        reviser.feed(2, "另一句", 1000, 1500)
        self.assertEqual(
            (first[0].seq, first[0].text, first[0].start_ms, first[0].end_ms),
            snapshot,
        )

    def test_output_is_monotonic_across_split_and_new_sentences(self):
        reviser = SubtitleReviser(max_line_chars=3)
        emitted = []
        emitted.extend(reviser.feed(1, "abcdefg", 0, 700))  # 0-700, split 3
        emitted.extend(reviser.feed(2, "hijkl", 700, 1200))  # 700-1200
        emitted.extend(reviser.feed(3, "mn", 1200, 1400))
        emitted.extend(reviser.flush())
        self.assert_caption_contract(emitted)
        self.assertEqual([c.seq for c in emitted], [1] * 3 + [2] * 2 + [3])
        self.assertEqual(
            "".join(c.text for c in emitted), "abcdefghijklmn"
        )
        keys = [(c.seq, c.text, c.start_ms, c.end_ms) for c in emitted]
        self.assertEqual(len(keys), len(set(keys)))

    # ------------------------------------------------------------------
    # whitespace and empty state
    # ------------------------------------------------------------------
    def test_blank_text_never_changes_pending(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "保留", 0, 1000), [])
        for blank in ("", " ", "\t\n", "   \u3000  ", "\r\n"):
            self.assertEqual(reviser.feed(1, blank, 1000, 2000), [])
        self.assertEqual(reviser.flush(), [Caption(1, "保留", 0, 1000)])

    def test_blank_text_does_not_create_pending(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(3, " \u3000 ", 0, 100), [])
        self.assertEqual(reviser.flush(), [])

    def test_flush_without_pending_twice(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.flush(), [])
        self.assertEqual(reviser.flush(), [])

    def test_whitespace_trimmed_and_collapsed(self):
        reviser = SubtitleReviser()
        self.assertEqual(reviser.feed(1, "  你好 \t 世界  ", 0, 1000), [])
        self.assertEqual(
            reviser.flush(), [Caption(1, "你好 世界", 0, 1000)]
        )

    # ------------------------------------------------------------------
    # splitting
    # ------------------------------------------------------------------
    def test_exact_limit_is_not_split(self):
        reviser = SubtitleReviser(max_line_chars=5)
        reviser.feed(1, "abcde", 0, 1000)
        self.assertEqual(reviser.flush(), [Caption(1, "abcde", 0, 1000)])

    def test_one_over_limit_splits_in_two(self):
        reviser = SubtitleReviser(max_line_chars=5)
        reviser.feed(1, "abcdef", 0, 1000)
        captions = reviser.flush()
        self.assertEqual(len(captions), 2)
        self.assertEqual("".join(c.text for c in captions), "abcdef")
        self.assertTrue(all(len(c.text) <= 5 for c in captions))

    def test_split_properties_exhaustive(self):
        for limit in range(1, 7):
            for length in range(1, 26):
                expected = (length + limit - 1) // limit
                for duration in (expected, expected + 1, expected + 7, 100):
                    reviser = SubtitleReviser(max_line_chars=limit)
                    text = "".join(chr(0x4E00 + i) for i in range(length))
                    start = 137
                    reviser.feed(5, text, start, start + duration)
                    captions = reviser.flush()
                    self.assertEqual(len(captions), expected)
                    self.assertEqual("".join(c.text for c in captions), text)
                    self.assertTrue(
                        all(1 <= len(c.text) <= limit for c in captions)
                    )
                    self.assertEqual(captions[0].start_ms, start)
                    self.assertEqual(captions[-1].end_ms, start + duration)
                    for left, right in zip(captions, captions[1:]):
                        self.assertEqual(left.end_ms, right.start_ms)
                    for caption in captions:
                        self.assertLess(caption.start_ms, caption.end_ms)
                        self.assertEqual(caption.seq, 5)
                    self.assert_caption_contract(captions)
                    self.assertEqual(reviser.flush(), [])

    def test_split_too_short_raises_and_keeps_pending(self):
        reviser = SubtitleReviser(max_line_chars=2)
        self.assertEqual(reviser.feed(1, "abcde", 0, 2), [])
        with self.assertRaises(ValueError):
            reviser.flush()
        with self.assertRaises(ValueError):
            reviser.flush()
        # Recover by lengthening the pending sentence.
        self.assertEqual(reviser.feed(1, "abcdef", 0, 4), [])
        captions = reviser.flush()
        self.assertEqual("".join(c.text for c in captions), "abcdef")
        self.assertEqual(captions[0].start_ms, 0)
        self.assertEqual(captions[-1].end_ms, 4)

    def test_split_failure_during_new_sentence_preserves_pending(self):
        reviser = SubtitleReviser(max_line_chars=2)
        reviser.feed(1, "abcde", 0, 2)
        with self.assertRaises(ValueError):
            reviser.feed(2, "新句", 2, 10)
        with self.assertRaises(ValueError):
            reviser.flush()
        # State is recoverable and still holds sentence 1 only.
        reviser.feed(1, "abcdef", 0, 6)
        captions = reviser.flush()
        self.assertEqual("".join(c.text for c in captions), "abcdef")

    def test_split_source_duplicate_after_flush_is_dropped(self):
        reviser = SubtitleReviser(max_line_chars=4)
        reviser.feed(1, "abcdefgh", 0, 10)
        first = reviser.flush()
        self.assertEqual(len(first), 2)
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 10), [])
        self.assertEqual(reviser.flush(), [])

    def test_duplicate_long_source_is_split_only_once(self):
        reviser = SubtitleReviser(max_line_chars=4)
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 8), [])
        self.assertEqual(reviser.feed(1, "abcdefgh", 0, 8), [])
        captions = reviser.flush()
        self.assertEqual(len(captions), 2)
        self.assertEqual("".join(c.text for c in captions), "abcdefgh")
        self.assertEqual(reviser.flush(), [])

    def test_late_fragment_after_flush_without_pending_is_dropped(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "ABC", 0, 1000)
        self.assertEqual(reviser.flush(), [Caption(1, "ABC", 0, 1000)])
        # Prefix-like extension still overlaps the committed interval, so it
        # must not rewrite or re-emit the committed caption.
        self.assertEqual(reviser.feed(1, "ABCD", 500, 1500), [])
        self.assertEqual(reviser.flush(), [])

    # ------------------------------------------------------------------
    # argument validation and atomicity
    # ------------------------------------------------------------------
    def test_invalid_max_line_chars(self):
        for value in (0, -1, -100, True, False, 1.0, "5", None):
            with self.assertRaises(ValueError):
                SubtitleReviser(max_line_chars=value)

    def test_invalid_feed_arguments_leave_pending_intact(self):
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
        self.assertEqual(reviser.flush(), [Caption(1, "原始", 0, 1000)])
        self.assertEqual(reviser.flush(), [])

    def test_invalid_feed_does_not_commit_pending_early(self):
        reviser = SubtitleReviser()
        reviser.feed(1, "原始", 0, 1000)
        # A valid call would commit "原始"; this one is invalid and must not.
        with self.assertRaises(ValueError):
            reviser.feed(2, "新句", 1000, 1000)
        self.assertEqual(reviser.flush(), [Caption(1, "原始", 0, 1000)])

    def test_duplicate_of_invalid_call_is_not_marked_seen(self):
        reviser = SubtitleReviser()
        with self.assertRaises(ValueError):
            reviser.feed(1, "文本", 100, 100)
        self.assertEqual(reviser.feed(1, "文本", 0, 100), [])
        self.assertEqual(reviser.flush(), [Caption(1, "文本", 0, 100)])

    # ------------------------------------------------------------------
    # multi-sentence ordering
    # ------------------------------------------------------------------
    def test_three_sentences_keep_order_text_and_first_seq(self):
        reviser = SubtitleReviser()
        emitted = []
        emitted.extend(reviser.feed(10, "第一句", 0, 500))
        emitted.extend(reviser.feed(11, "第二句", 500, 1000))
        emitted.extend(reviser.feed(12, "第三句", 1000, 1500))
        emitted.extend(reviser.flush())
        self.assertEqual(
            emitted,
            [
                Caption(10, "第一句", 0, 500),
                Caption(11, "第二句", 500, 1000),
                Caption(12, "第三句", 1000, 1500),
            ],
        )
        self.assert_caption_contract(emitted)

    def test_three_sentences_with_gaps_and_splits(self):
        reviser = SubtitleReviser(max_line_chars=3)
        emitted = []
        emitted.extend(reviser.feed(1, "abcdef", 0, 700))
        emitted.extend(reviser.feed(2, "ghij", 800, 1300))
        emitted.extend(reviser.feed(3, "kl", 1400, 1800))
        emitted.extend(reviser.flush())
        self.assert_caption_contract(emitted)
        self.assertEqual([c.seq for c in emitted], [1, 1, 2, 2, 3])
        self.assertEqual("".join(c.text for c in emitted), "abcdefghijkl")
        self.assertEqual(emitted[0].start_ms, 0)
        self.assertEqual(emitted[-1].end_ms, 1800)

    # ------------------------------------------------------------------
    # dataclass shape
    # ------------------------------------------------------------------
    def test_caption_is_dataclass_with_expected_fields(self):
        self.assertTrue(dataclasses.is_dataclass(Caption))
        names = [field.name for field in dataclasses.fields(Caption)]
        self.assertEqual(names, ["seq", "text", "start_ms", "end_ms"])
        caption = Caption(seq=1, text="x", start_ms=0, end_ms=1)
        self.assertEqual((caption.seq, caption.text), (1, "x"))
        self.assertEqual((caption.start_ms, caption.end_ms), (0, 1))

    # ------------------------------------------------------------------
    # randomized invariants
    # ------------------------------------------------------------------
    def test_random_stream_output_invariants(self):
        rng = random.Random(0x5EED)
        alphabet = "ab c\u4E00\u3000"
        for _ in range(150):
            limit = rng.randint(1, 7)
            reviser = SubtitleReviser(max_line_chars=limit)
            emitted = []
            seen = set()
            for _ in range(50):
                seq = rng.randint(0, 3)
                text = "".join(
                    rng.choice(alphabet) for _ in range(rng.randint(0, 12))
                )
                start = rng.randint(0, 80)
                end = start + rng.randint(1, 20)
                try:
                    out = reviser.feed(seq, text, start, end)
                except ValueError:
                    out = []
                self.assert_caption_contract(out, emitted[-1].end_ms if emitted else None)
                for caption in out:
                    self.assertLessEqual(len(caption.text), limit)
                    self.assertTrue(caption.text)
                    key = (
                        caption.seq,
                        caption.text,
                        caption.start_ms,
                        caption.end_ms,
                    )
                    self.assertNotIn(key, seen)
                    seen.add(key)
                emitted.extend(out)
            for _ in range(3):
                try:
                    out = reviser.flush()
                except ValueError:
                    out = []
                self.assert_caption_contract(out, emitted[-1].end_ms if emitted else None)
                emitted.extend(out)
            self.assert_caption_contract(emitted)


class ResourceReviewTest(unittest.TestCase):
    """Resource checks for the original "no unbounded cache" constraint."""

    def test_flush_does_not_leave_unbounded_dedupe_cache(self):
        reviser = SubtitleReviser()
        cycles = 5000
        for index in range(cycles):
            self.assertEqual(
                reviser.feed(
                    index,
                    "句子%d" % index,
                    index * 1000,
                    index * 1000 + 500,
                ),
                [],
            )
            self.assertEqual(len(reviser.flush()), 1)
        # Every sentence above is committed and flushed.  Keeping a bounded
        # recent-history cache is fine; linear growth per sentence is not.
        retained = len(reviser._seen)
        self.assertLessEqual(
            retained,
            1024,
            "dedupe cache retained %d entries after %d feed+flush cycles"
            % (retained, cycles),
        )

    def test_exception_paths_do_not_grow_dedupe_cache(self):
        reviser = SubtitleReviser(max_line_chars=2)
        self.assertEqual(reviser.feed(1, "abcde", 0, 2), [])
        before = len(reviser._seen)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.flush()
        # Invalid arguments are rejected before any cache mutation.
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.feed("bad", "x", 0, 1)
        self.assertEqual(len(reviser._seen), before)

    def test_single_sentence_revision_cache_is_bounded(self):
        reviser = SubtitleReviser()
        for end_ms in range(1, 5001):
            self.assertEqual(reviser.feed(1, "a", 0, end_ms), [])
        self.assertLessEqual(len(reviser._seen), 1024)
        self.assertEqual(
            reviser.flush(), [Caption(1, "a", 0, 5000)]
        )
        self.assertLessEqual(len(reviser._seen), 1024)

    def test_exception_path_with_full_cache_stays_bounded(self):
        reviser = SubtitleReviser(max_line_chars=2)
        for index in range(3000):
            reviser.feed(1, "a%04d" % index, 0, 2)
        baseline = len(reviser._seen)
        self.assertLessEqual(baseline, 1024)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.feed(2, "新句", 2, 5)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.feed("bad", "x", 0, 1)
        for _ in range(200):
            with self.assertRaises(ValueError):
                reviser.flush()
        self.assertEqual(len(reviser._seen), baseline)


if __name__ == "__main__":
    unittest.main()
