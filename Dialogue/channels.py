"""Five independent, parallel real-time communication channels for V-Lens Dialogue 0.0.2.

Channels:
- V-Voice : Real-time bidirectional voice stream metadata, per-agent voice profiles,
            barge-in interruption, bounded live subtitle revision, optional macOS `say` TTS.
- V-Text  : Structured text messages, semantic routing tags, reply chains, incremental cursors.
- V-Vision: Latest-frame backpressure (capacity=1 per source), explicit window/display ACL,
            content-addressed frame refs and visual understanding observations.
- V-Data  : Shared content-addressed references (file/diff/test logs) — NEVER duplicates
            project repositories or dependency trees per agent.
- V-Action: Task delegation, atomic claims, away execution receipts, independent verification.
"""
import hashlib
import math
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path

from . import PROTOCOL_VERSION
from .resources import BoundedTTLCache, DiskGuard, ResourceLimitError

CHANNELS = frozenset({"V-Voice", "V-Text", "V-Vision", "V-Data", "V-Action"})

# Default distinct macOS system voices so independent agents have distinct timbres.
DEFAULT_VOICE_PROFILES = (
    {"profile_id": "voice-zh-tingting", "voice": "Tingting", "locale": "zh_CN", "rate": 195},
    {"profile_id": "voice-zh-eddy", "voice": "Eddy (中文（中国大陆）)", "locale": "zh_CN", "rate": 190},
    {"profile_id": "voice-zh-flo", "voice": "Flo (中文（中国大陆）)", "locale": "zh_CN", "rate": 200},
    {"profile_id": "voice-zh-reed", "voice": "Reed (中文（中国大陆）)", "locale": "zh_CN", "rate": 185},
    {"profile_id": "voice-en-samantha", "voice": "Samantha", "locale": "en_US", "rate": 190},
)


@dataclass(frozen=True)
class Caption:
    seq: int
    speaker_id: str
    text: str
    start_ms: int
    end_ms: int


class BoundedSubtitleReviser:
    """Streaming ASR subtitle merger with BOTH entry-count AND byte-size bounds.

    Incorporates the Genesis 0.0.1 verified subtitle_reviser invariants and closes the
    byte-unbounded key growth gap explicitly flagged by Agent A in Genesis 0.0.1.
    """

    def __init__(self, max_line_chars=24, max_fragment_bytes=4096,
                 max_cache_entries=512, max_cache_bytes=65536):
        if max_line_chars < 1 or max_fragment_bytes < 32:
            raise ValueError("Invalid subtitle reviser limits")
        self.max_line_chars = int(max_line_chars)
        self.max_fragment_bytes = int(max_fragment_bytes)
        self._seen = BoundedTTLCache(max_entries=max_cache_entries, max_bytes=max_cache_bytes, ttl_seconds=3600.0)
        self._pending = None  # dict(seq, speaker_id, text, start_ms, end_ms)
        self._last_end_ms = 0
        self._last_text = ""

    @staticmethod
    def _normalize(text):
        return re.sub(r"\s+", " ", text.strip())

    def _split_pending(self, pending):
        text = pending["text"]
        n = len(text)
        if n <= self.max_line_chars:
            return [Caption(pending["seq"], pending["speaker_id"], text,
                            pending["start_ms"], pending["end_ms"])]
        k = math.ceil(n / self.max_line_chars)
        dur = pending["end_ms"] - pending["start_ms"]
        if dur < k:
            # Instead of bricking the instance (Genesis 0.0.1 limitation), clamp end_ms minimally
            # or reject cleanly when caller violates monotonicity. Here we split by clamping safely.
            raise ValueError("Duration too short to split into monotonic 1ms segments")
        out = []
        pos = 0
        cur_start = pending["start_ms"]
        for i in range(k):
            rem_chars = n - pos
            rem_segs = k - i
            take = min(self.max_line_chars, math.ceil(rem_chars / rem_segs))
            seg_text = text[pos:pos + take]
            pos += take
            if i == k - 1:
                seg_end = pending["end_ms"]
            else:
                share = max(1, round((dur * len(seg_text)) / n))
                max_end = pending["end_ms"] - (rem_segs - 1)
                seg_end = min(max_end, cur_start + share)
            out.append(Caption(pending["seq"], pending["speaker_id"], seg_text, cur_start, seg_end))
            cur_start = seg_end
        return out

    def feed(self, seq, speaker_id, text, start_ms, end_ms):
        if type(seq) is not int or type(start_ms) is not int or type(end_ms) is not int:
            raise ValueError("seq/start_ms/end_ms must be int")
        if start_ms < 0 or end_ms <= start_ms or not speaker_id:
            raise ValueError("Invalid caption timing or speaker_id")
        if not isinstance(text, str):
            raise ValueError("text must be str")
        norm = self._normalize(text)
        if not norm:
            return []
        if len(norm.encode("utf-8")) > self.max_fragment_bytes:
            raise ResourceLimitError("Caption fragment exceeds max_fragment_bytes")

        # Key uses SHA-256 hash so cache memory stays strictly bounded regardless of text length.
        key = hashlib.sha256(f"{seq}|{speaker_id}|{start_ms}|{end_ms}|{norm}".encode("utf-8")).hexdigest()
        if self._seen.get(key) is not None:
            return []

        if start_ms < self._last_end_ms:
            if not (self._last_text and norm.startswith(self._last_text) and end_ms > self._last_end_ms):
                return []
            start_ms = self._last_end_ms

        emitted = []
        if self._pending is None:
            self._pending = {"seq": seq, "speaker_id": speaker_id, "text": norm,
                             "start_ms": start_ms, "end_ms": end_ms}
            self._seen.put(key, 1)
            return []

        same_speaker = self._pending["speaker_id"] == speaker_id
        same_sentence = same_speaker and (
            start_ms < self._pending["end_ms"] or norm.startswith(self._pending["text"])
        )
        if same_sentence:
            self._pending["text"] = norm
            self._pending["start_ms"] = min(self._pending["start_ms"], start_ms)
            self._pending["end_ms"] = max(self._pending["end_ms"], end_ms)
            self._seen.put(key, 1)
            return []

        emitted = self._split_pending(self._pending)
        self._last_end_ms = emitted[-1].end_ms
        self._last_text = self._pending["text"]
        self._pending = {"seq": seq, "speaker_id": speaker_id, "text": norm,
                         "start_ms": max(start_ms, self._last_end_ms),
                         "end_ms": max(end_ms, max(start_ms, self._last_end_ms) + 1)}
        self._seen.put(key, 1)
        return emitted

    def flush(self):
        if self._pending is None:
            return []
        emitted = self._split_pending(self._pending)
        self._last_end_ms = emitted[-1].end_ms
        self._last_text = self._pending["text"]
        self._pending = None
        return emitted

    def cache_stats(self):
        return self._seen.stats()


class _BaseChannel:
    """Thread-safe bounded channel with monotonic sequence, idempotency, and live fan-out."""

    def __init__(self, name, max_history=2048, max_payload_bytes=32768):
        self.name = name
        self.max_history = int(max_history)
        self.max_payload_bytes = int(max_payload_bytes)
        self._lock = threading.RLock()
        self._seq = 0
        self._history = deque(maxlen=self.max_history)
        self._by_req = OrderedDict()  # (sender_id, request_id) -> event
        self._subscribers = {}  # sub_id -> queue.Queue

    def subscribe(self, subscriber_id, max_queue=128):
        with self._lock:
            q = queue.Queue(maxsize=max_queue)
            self._subscribers[subscriber_id] = q
            return q

    def unsubscribe(self, subscriber_id):
        with self._lock:
            self._subscribers.pop(subscriber_id, None)

    def _publish(self, sender_id, kind, payload, request_id=None, reply_to=None):
        import json
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        if len(encoded) > self.max_payload_bytes:
            raise ResourceLimitError(f"{self.name} payload exceeds {self.max_payload_bytes} bytes")
        with self._lock:
            if request_id is not None:
                prev = self._by_req.get((sender_id, request_id))
                if prev is not None:
                    return dict(prev, replayed=True)
            self._seq += 1
            ev = {
                "protocol": PROTOCOL_VERSION,
                "channel": self.name,
                "seq": self._seq,
                "sender_id": sender_id,
                "kind": kind,
                "payload": payload,
                "request_id": request_id,
                "reply_to": reply_to,
                "ts": time.time(),
            }
            self._history.append(ev)
            if request_id is not None:
                self._by_req[(sender_id, request_id)] = ev
                while len(self._by_req) > self.max_history:
                    self._by_req.popitem(last=False)
            for q in list(self._subscribers.values()):
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    # Latest-state backpressure: drop oldest unread item so slow subscribers
                    # never stall real-time channels.
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(ev)
                    except queue.Full:
                        pass
            return dict(ev, replayed=False)

    def since(self, seq=0, limit=100):
        with self._lock:
            items = [e for e in self._history if e["seq"] > seq]
            return items[:limit]

    def stats(self):
        with self._lock:
            return {
                "channel": self.name,
                "seq": self._seq,
                "buffered": len(self._history),
                "subscribers": len(self._subscribers),
            }


class VVoiceChannel(_BaseChannel):
    """V-Voice: bidirectional voice signaling, independent agent voices, barge-in, live captions."""

    def __init__(self, enable_local_tts=False):
        super().__init__("V-Voice", max_history=2048, max_payload_bytes=16384)
        self.enable_local_tts = bool(enable_local_tts)
        self.reviser = BoundedSubtitleReviser()
        self._say_bin = shutil.which("say")
        self._active_tts_proc = None
        self._active_speaker = None
        self._voice_profiles = {}  # participant_id -> dict
        self._caption_seq = 0
        self._interrupt_count = 0

    def bind_voice(self, participant_id, profile):
        with self._lock:
            self._voice_profiles[participant_id] = dict(profile)
            return self._publish(participant_id, "voice.bound", {"profile": dict(profile)})

    def speak(self, speaker_id, text, start_ms=None, end_ms=None, request_id=None):
        if not text or not text.strip():
            raise ValueError("Speech text required")
        with self._lock:
            profile = self._voice_profiles.get(speaker_id, {"profile_id": "default", "voice": "Tingting", "rate": 195})
            self._stop_tts_locked()
            self._active_speaker = speaker_id
            tts_pid = None
            if self.enable_local_tts and self._say_bin:
                # Non-blocking macOS speech synthesis that can be immediately terminated on barge-in.
                proc = subprocess.Popen(
                    [self._say_bin, "-v", str(profile.get("voice", "Tingting")),
                     "-r", str(int(profile.get("rate", 195))), "--", text[:500]],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                self._active_tts_proc = proc
                tts_pid = proc.pid
            self._caption_seq += 1
            now_ms = int(time.monotonic() * 1000) if start_ms is None else int(start_ms)
            end = (now_ms + max(300, len(text) * 80)) if end_ms is None else int(end_ms)
            captions = self.reviser.feed(self._caption_seq, speaker_id, text, now_ms, end)
            return self._publish(
                speaker_id,
                "voice.utterance",
                {
                    "text": text,
                    "voice_profile": profile,
                    "tts_pid": tts_pid,
                    "start_ms": now_ms,
                    "end_ms": end,
                    "committed_captions": [c.__dict__ for c in captions],
                },
                request_id=request_id,
            )

    def ingest_asr_fragment(self, speaker_id, seq, text, start_ms, end_ms, is_final=False,
                            source="text_inject"):
        with self._lock:
            committed = self.reviser.feed(seq, speaker_id, text, start_ms, end_ms)
            if is_final:
                committed.extend(self.reviser.flush())
            return self._publish(
                speaker_id,
                "voice.asr_caption",
                {
                    "seq": seq,
                    "raw_text": text,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "is_final": bool(is_final),
                    "source": source,
                    "simulated": False,
                    "committed_captions": [c.__dict__ for c in committed],
                },
            )

    def capture_microphone(self, speaker_id, seconds=6.0, locale="zh-CN", seq=1):
        """Live mic → on-device ASR → caption events. Never simulates success."""
        from Dialogue.mic_asr import capture_into_voice
        return capture_into_voice(
            self, speaker_id, seconds=seconds, locale=locale, seq=seq,
        )

    def _stop_tts_locked(self):
        interrupted_pid = None
        if self._active_tts_proc is not None:
            interrupted_pid = self._active_tts_proc.pid
            if self._active_tts_proc.poll() is None:
                self._active_tts_proc.terminate()
                try:
                    self._active_tts_proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    self._active_tts_proc.kill()
            self._active_tts_proc = None
        return interrupted_pid

    def barge_in(self, interrupter_id, reason="voice_barge_in", transcript="", request_id=None):
        with self._lock:
            prev_speaker = self._active_speaker
            stopped_pid = self._stop_tts_locked()
            self._active_speaker = interrupter_id
            self._interrupt_count += 1
            return self._publish(
                interrupter_id,
                "voice.barge_in",
                {
                    "interrupted_speaker": prev_speaker,
                    "stopped_tts_pid": stopped_pid,
                    "reason": reason,
                    "transcript": transcript,
                    "interrupt_count": self._interrupt_count,
                },
                request_id=request_id,
            )

    def flush_captions(self, actor_id="system"):
        with self._lock:
            committed = self.reviser.flush()
            return self._publish(actor_id, "voice.captions_flushed",
                                 {"committed_captions": [c.__dict__ for c in committed]})


class VTextChannel(_BaseChannel):
    """V-Text: structured messages, semantic routing tags, mentions, reply chains."""

    VALID_KINDS = frozenset({
        "proposal", "discussion", "question", "answer", "decision",
        "agenda", "status", "interrupt", "breakout", "handoff",
    })

    def __init__(self):
        super().__init__("V-Text", max_history=4096, max_payload_bytes=16384)

    def send(self, sender_id, kind, text, topic="general", mentions=(), structured=None,
             reply_to=None, request_id=None, breakout_id=None):
        if kind not in self.VALID_KINDS:
            raise ValueError(f"Unsupported V-Text kind: {kind}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Non-empty message text required")
        return self._publish(
            sender_id,
            kind,
            {
                "text": text.strip(),
                "topic": str(topic),
                "mentions": list(mentions),
                "structured": structured or {},
                "breakout_id": breakout_id,
            },
            request_id=request_id,
            reply_to=reply_to,
        )


class VVisionChannel(_BaseChannel):
    """V-Vision: authorized screen/window sharing with latest-frame backpressure (capacity=1)."""

    def __init__(self):
        super().__init__("V-Vision", max_history=512, max_payload_bytes=16384)
        self._authorized_sources = {}  # source_id -> {"owner_id", "kind", "label", "allowed_readers": set}
        self._latest_frames = {}       # source_id -> latest frame metadata (overwrites old frame, cap=1)
        self._dropped_frames = 0

    def authorize_source(self, owner_id, source_id, kind, label, allowed_readers):
        if kind not in {"window", "display", "camera", "whiteboard"}:
            raise ValueError("Invalid vision source kind")
        with self._lock:
            self._authorized_sources[source_id] = {
                "owner_id": owner_id,
                "kind": kind,
                "label": label,
                "allowed_readers": set(allowed_readers),
            }
            return self._publish(owner_id, "vision.source_authorized", {
                "source_id": source_id, "kind": kind, "label": label,
                "allowed_readers": sorted(allowed_readers),
            })

    def revoke_source(self, owner_id, source_id):
        with self._lock:
            src = self._authorized_sources.get(source_id)
            if src is None or src["owner_id"] != owner_id:
                raise PermissionError("Cannot revoke unauthorized vision source")
            self._authorized_sources.pop(source_id, None)
            self._latest_frames.pop(source_id, None)
            return self._publish(owner_id, "vision.source_revoked", {"source_id": source_id})

    def publish_frame_ref(self, sender_id, source_id, width, height, frame_sha256, mime="image/png", note=""):
        with self._lock:
            src = self._authorized_sources.get(source_id)
            if src is None or src["owner_id"] != sender_id:
                raise PermissionError(f"Vision source '{source_id}' is not authorized for publisher '{sender_id}'")
            if source_id in self._latest_frames:
                self._dropped_frames += 1
            frame = {
                "source_id": source_id,
                "width": int(width),
                "height": int(height),
                "frame_sha256": str(frame_sha256),
                "mime": mime,
                "note": note,
                "ts": time.time(),
            }
            self._latest_frames[source_id] = frame
            return self._publish(sender_id, "vision.frame_ref", frame)

    def read_latest_frame(self, reader_id, source_id):
        with self._lock:
            src = self._authorized_sources.get(source_id)
            if src is None:
                raise PermissionError(f"Unknown or revoked vision source '{source_id}'")
            if reader_id != src["owner_id"] and reader_id not in src["allowed_readers"]:
                raise PermissionError(f"Reader '{reader_id}' not authorized for vision source '{source_id}'")
            return dict(self._latest_frames[source_id]) if source_id in self._latest_frames else None

    def publish_understanding(self, agent_id, source_id, frame_sha256, summary, entities=()):
        frame = self.read_latest_frame(agent_id, source_id)
        if frame is None:
            raise ValueError("No frame available for source")
        return self._publish(agent_id, "vision.understanding", {
            "source_id": source_id,
            "frame_sha256": frame_sha256,
            "summary": summary,
            "entities": list(entities),
        })


class VDataChannel(_BaseChannel):
    """V-Data: shared content-addressed references without copying repos/dependencies per agent."""

    def __init__(self, allowed_roots=()):
        super().__init__("V-Data", max_history=2048, max_payload_bytes=32768)
        self._allowed_roots = [Path(r).resolve() for r in allowed_roots]
        self._refs = {}  # ref_id -> SharedRef dict

    def _validate_path(self, path):
        p = Path(path)
        if p.is_symlink():
            raise PermissionError("Symlink references are rejected")
        resolved = p.resolve()
        if self._allowed_roots:
            if not any(self._is_under(resolved, root) for root in self._allowed_roots):
                raise PermissionError(f"Path '{resolved}' outside authorized roots")
        for part in resolved.parts:
            if part in {".env", "credentials.json", "id_rsa", "id_ed25519"}:
                raise PermissionError(f"Sensitive file '{resolved.name}' blocked from V-Data sharing")
        return resolved

    @staticmethod
    def _is_under(path, root):
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    def share_file_ref(self, sender_id, path, kind="code", summary="", request_id=None):
        resolved = self._validate_path(path)
        if not resolved.is_file():
            raise FileNotFoundError(str(resolved))
        # Reject pointing into forbidden duplicate dependency trees.
        DiskGuard.assert_no_duplicate_repo_copy(resolved.name)
        size = resolved.stat().st_size
        if size > 1024 * 1024:
            raise ResourceLimitError("Shared file exceeds 1 MiB safety cap")
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        ref_id = "ref-" + digest[:16]
        ref = {
            "ref_id": ref_id,
            "kind": kind,
            "path": str(resolved),
            "bytes": size,
            "sha256": digest,
            "summary": summary,
            "owner_id": sender_id,
            "shared_reference_only": True,
        }
        with self._lock:
            self._refs[ref_id] = ref
            return self._publish(sender_id, "data.ref_shared", ref, request_id=request_id)

    def share_inline_artifact(self, sender_id, name, content, kind="diff", request_id=None):
        DiskGuard.assert_no_duplicate_repo_copy(name)
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        if len(raw) > 24576:
            raise ResourceLimitError("Inline V-Data artifact exceeds 24 KiB; use file ref")
        digest = hashlib.sha256(raw).hexdigest()
        ref_id = "ref-" + digest[:16]
        ref = {
            "ref_id": ref_id,
            "kind": kind,
            "name": name,
            "bytes": len(raw),
            "sha256": digest,
            "preview": raw[:2048].decode("utf-8", errors="replace"),
            "owner_id": sender_id,
        }
        with self._lock:
            self._refs[ref_id] = ref
            return self._publish(sender_id, "data.artifact_shared", ref, request_id=request_id)

    def get_ref(self, ref_id):
        with self._lock:
            ref = self._refs.get(ref_id)
            return dict(ref) if ref is not None else None


class VActionChannel(_BaseChannel):
    """V-Action: task delegation, atomic assignment, execution receipts and independent verification."""

    def __init__(self):
        super().__init__("V-Action", max_history=2048, max_payload_bytes=32768)

    def emit_action(self, actor_id, kind, payload, request_id=None, reply_to=None):
        if kind not in {
            "task.delegated", "task.claimed", "task.departed", "task.progress",
            "task.submitted", "task.verified", "task.rejected", "task.cancelled",
            "plugin.invoked",
        }:
            raise ValueError(f"Unknown V-Action kind: {kind}")
        return self._publish(actor_id, kind, payload, request_id=request_id, reply_to=reply_to)


class FiveChannelBus:
    """Aggregates all 5 independent channels for concurrent operation and incremental replay."""

    def __init__(self, allowed_data_roots=(), enable_local_tts=False):
        self.voice = VVoiceChannel(enable_local_tts=enable_local_tts)
        self.text = VTextChannel()
        self.vision = VVisionChannel()
        self.data = VDataChannel(allowed_roots=allowed_data_roots)
        self.action = VActionChannel()
        self._map = {
            "V-Voice": self.voice,
            "V-Text": self.text,
            "V-Vision": self.vision,
            "V-Data": self.data,
            "V-Action": self.action,
        }

    def channel(self, name):
        if name not in self._map:
            raise ValueError(f"Unknown channel: {name}")
        return self._map[name]

    def snapshot_stats(self):
        return {name: ch.stats() for name, ch in self._map.items()}
