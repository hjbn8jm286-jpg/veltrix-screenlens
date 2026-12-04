"""Streaming ASR subtitle revision with stable, monotonic output.

The module is pure standard library and keeps all state on the instance.
It performs no I/O and prints nothing.

Boundary rule implemented here
------------------------------
A new fragment is a revision of the open sentence when either

* its ``start_ms`` is strictly before the pending ``end_ms`` (time overlap), or
* its normalized text is a *strict* extension of the pending text
  (``pending.text`` is a proper prefix).

Equality of text with a disjoint time range is deliberately treated as a new
sentence: real repeated speech ("好的", then "好的" later) must survive, and
the contract forbids de-duplicating on text alone.  A fragment may only revise
the pending sentence, never an already emitted one.  A late fragment that
overlaps emitted time and is not a continued prefix of the pending sentence is
dropped, while a continued prefix has its start clamped to the last emitted
end so that output order stays monotonic and non-overlapping.

Dedupe memory is bounded.  Keys are kept in an LRU capped at
``_MAX_SEEN_KEYS`` while a sentence is open and are cleared when that sentence
is successfully finalized.  A replayed committed fragment cannot be emitted
again because its ``start_ms`` is before ``_last_end`` and the monotonic/late
gate drops it even after its key has been forgotten.
"""

from collections import OrderedDict
from dataclasses import dataclass
from typing import List, Optional, Tuple

__all__ = ["Caption", "SubtitleReviser"]


@dataclass(frozen=True)
class Caption:
    """One emitted subtitle line."""

    seq: int
    text: str
    start_ms: int
    end_ms: int


@dataclass
class _Pending:
    """Mutable sentence currently being revised."""

    seq: int
    text: str
    start_ms: int
    end_ms: int


def _is_int(value: object) -> bool:
    """True for plain ints; bool is an int subclass and is rejected."""

    return isinstance(value, int) and not isinstance(value, bool)


class SubtitleReviser:
    """Merge streaming ASR fragments into stable subtitle lines.

    Args:
        max_line_chars: Maximum number of characters in an emitted line.
    """

    _MAX_SEEN_KEYS = 1024

    def __init__(self, max_line_chars: int = 20) -> None:
        if not _is_int(max_line_chars) or max_line_chars < 1:
            raise ValueError("max_line_chars must be an int >= 1")
        self.max_line_chars: int = max_line_chars
        self._pending: Optional[_Pending] = None
        self._last_end: Optional[int] = None
        self._seen: "OrderedDict[Tuple[int, str, int, int], None]" = (
            OrderedDict()
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def feed(
        self, seq: int, text: str, start_ms: int, end_ms: int
    ) -> List[Caption]:
        """Consume one ASR fragment and return newly committed captions.

        Returning an empty list does not imply the fragment was ignored: it
        may have been merged into the pending sentence or rejected as a
        duplicate/late fragment.
        """

        self._validate_feed(seq, text, start_ms, end_ms)
        normalized = " ".join(text.split())

        # Blank input never opens, changes or emits a sentence.
        if not normalized:
            return []

        key = (seq, normalized, start_ms, end_ms)
        if key in self._seen:
            # Exact replay of an accepted fragment.  This is the only form of
            # de-duplication: equal text with a different time or seq is real
            # repeated speech and must be kept.
            self._seen.move_to_end(key)
            return []

        # A fragment that starts inside already-emitted time can never rewrite
        # a committed caption.  The sole exception is a continuation of the
        # still-pending sentence's prefix; even then its start is clamped so
        # the eventual output does not overlap the committed stream.
        if self._last_end is not None and start_ms < self._last_end:
            if self._pending is None:
                return []
            if end_ms <= self._last_end:
                return []
            if not normalized.startswith(self._pending.text):
                return []
            start_ms = self._last_end

        pending = self._pending
        if pending is None:
            self._pending = _Pending(seq, normalized, start_ms, end_ms)
            self._remember(key)
            return []

        is_prefix = normalized.startswith(pending.text)
        same_sentence = start_ms < pending.end_ms or (
            is_prefix and len(normalized) > len(pending.text)
        )
        if same_sentence:
            pending.text = normalized
            pending.start_ms = min(pending.start_ms, start_ms)
            pending.end_ms = max(pending.end_ms, end_ms)
            if self._last_end is not None:
                pending.start_ms = max(pending.start_ms, self._last_end)
            self._remember(key)
            return []

        # A genuinely new sentence: commit the pending one first.  Splitting
        # may raise ValueError, in which case nothing has been mutated yet.
        emitted = self._finalize_pending()
        self._pending = _Pending(seq, normalized, start_ms, end_ms)
        self._remember(key)
        return emitted

    def flush(self) -> List[Caption]:
        """Commit the pending sentence, if any, and clear it."""

        if self._pending is None:
            return []
        return self._finalize_pending()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_feed(
        seq: int, text: str, start_ms: int, end_ms: int
    ) -> None:
        if not _is_int(seq):
            raise ValueError("seq must be an int")
        if not isinstance(text, str):
            raise ValueError("text must be a str")
        if not _is_int(start_ms):
            raise ValueError("start_ms must be an int")
        if not _is_int(end_ms):
            raise ValueError("end_ms must be an int")
        if start_ms < 0:
            raise ValueError("start_ms must be >= 0")
        if end_ms <= start_ms:
            raise ValueError("end_ms must be greater than start_ms")

    def _remember(self, key: Tuple[int, str, int, int]) -> None:
        """Record an accepted fragment, evicting the oldest key past the cap."""

        self._seen[key] = None
        self._seen.move_to_end(key)
        while len(self._seen) > self._MAX_SEEN_KEYS:
            self._seen.popitem(last=False)

    def _finalize_pending(self) -> List[Caption]:
        """Split and emit the pending sentence; clear it only on success."""

        pending = self._pending
        if pending is None:
            return []
        captions = self._split(pending)
        self._pending = None
        # Every cached key belongs to the sentence just committed.  Committed
        # fragments cannot be re-emitted: a replay starts before _last_end and
        # is rejected by the late/monotonic gate, so the cache can be emptied.
        self._seen.clear()
        if self._last_end is None:
            self._last_end = pending.end_ms
        else:
            self._last_end = max(self._last_end, pending.end_ms)
        return captions

    def _split(self, pending: _Pending) -> List[Caption]:
        text = pending.text
        length = len(text)
        if length <= self.max_line_chars:
            return [
                Caption(
                    seq=pending.seq,
                    text=text,
                    start_ms=pending.start_ms,
                    end_ms=pending.end_ms,
                )
            ]

        count = (length + self.max_line_chars - 1) // self.max_line_chars
        duration = pending.end_ms - pending.start_ms
        if duration < count:
            raise ValueError(
                "sentence duration is too short to split into "
                "{} non-empty segments".format(count)
            )

        # Balanced character split: every chunk is <= max_line_chars and the
        # chunk lengths sum exactly to the original text length.
        base, extra = divmod(length, count)
        lengths = [base + (1 if index < extra else 0) for index in range(count)]

        # Reserve 1 ms per chunk, then distribute the remaining time in
        # proportion to chunk length.  Boundaries are strictly increasing and
        # the final boundary is exactly pending.end_ms.
        captions: List[Caption] = []
        cursor = 0
        consumed = 0
        spare = duration - count
        for index, chunk_length in enumerate(lengths):
            consumed += chunk_length
            start_ms = pending.start_ms + index + (spare * (consumed - chunk_length)) // length
            end_ms = pending.start_ms + (index + 1) + (spare * consumed) // length
            captions.append(
                Caption(
                    seq=pending.seq,
                    text=text[cursor : cursor + chunk_length],
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            )
            cursor += chunk_length
        return captions
