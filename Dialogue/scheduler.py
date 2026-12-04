"""Event-driven meeting scheduler, semantic router, anti-loop and anti-repetition guard.

Implements Dialogue 0.0.2 section 4:
- Deterministic L0 semantic routing & event-driven wake decisions (ECONOMY-compliant).
- Conflict resolution for floor requests (human barge-in > designated > priority hand > agenda match).
- Anti-repetition filter (normalized text + token Jaccard similarity + per-speaker cooldown).
- Anti-cycle delegation graph guard (DFS cycle check + max depth + max fanout).
"""
import re
import threading
import time
from collections import deque

from .resources import BudgetAndConcurrencyGuard, ResourceLimitError


def _tokenize(text):
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", str(text).lower()).strip()
    tokens = set()
    for chunk in cleaned.split():
        if re.search(r"[\u4e00-\u9fff]", chunk):
            # Character bigrams for Chinese phrases so similarity works without external tokenizers.
            if len(chunk) == 1:
                tokens.add(chunk)
            else:
                for i in range(len(chunk) - 1):
                    tokens.add(chunk[i:i + 2])
        else:
            tokens.add(chunk)
    return tokens


def jaccard_similarity(a, b):
    ta, tb = _tokenize(a), _tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(len(ta | tb))


class DelegationLoopError(RuntimeError):
    """Raised when a task delegation would form a cycle or breach depth/fanout bounds."""


class MeetingScheduler:
    """Routes meeting events to relevant independent agents while preventing waste and loops."""

    def __init__(self, budget_guard=None, similarity_threshold=0.82,
                 cooldown_seconds=5.0, max_delegation_depth=3, max_delegation_fanout=4,
                 clock=time.monotonic):
        self.budget = budget_guard or BudgetAndConcurrencyGuard()
        self.similarity_threshold = float(similarity_threshold)
        self.cooldown_seconds = float(cooldown_seconds)
        self.max_delegation_depth = int(max_delegation_depth)
        self.max_delegation_fanout = int(max_delegation_fanout)
        self._clock = clock
        self._lock = threading.Lock()
        self._agent_profiles = {}    # agent_id -> {"topics": set, "capabilities": set, "adapter": str}
        self._recent_messages = deque(maxlen=64)  # (ts, speaker_id, text)
        self._last_spoke_at = {}     # speaker_id -> monotonic ts
        self._delegation_edges = {}  # creator_id -> list[(assignee_id, task_id)]
        self._task_depth = {}        # task_id -> int
        self._task_children = {}     # parent_task_id -> int

    def register_agent_profile(self, agent_id, topics, capabilities, adapter):
        with self._lock:
            self._agent_profiles[agent_id] = {
                "topics": {str(t).lower() for t in topics},
                "capabilities": set(capabilities),
                "adapter": str(adapter),
            }

    def check_message_allowed(self, speaker_id, text, is_human=False):
        """Reject near-duplicate spam or rapid-fire agent loops to prevent token waste."""
        if is_human:
            with self._lock:
                self._recent_messages.append((self._clock(), speaker_id, text))
                self._last_spoke_at[speaker_id] = self._clock()
            return {"allowed": True, "reason": "human_exempt"}

        now = self._clock()
        with self._lock:
            last = self._last_spoke_at.get(speaker_id)
            if last is not None and (now - last) < self.cooldown_seconds:
                return {"allowed": False, "reason": "speaker_cooldown", "wait_seconds": round(self.cooldown_seconds - (now - last), 2)}
            for ts, prev_speaker, prev_text in self._recent_messages:
                if (now - ts) > 120.0:
                    continue
                sim = jaccard_similarity(text, prev_text)
                if sim >= self.similarity_threshold:
                    return {
                        "allowed": False,
                        "reason": "repetitive_discussion",
                        "similarity": round(sim, 3),
                        "similar_to_speaker": prev_speaker,
                    }
            self._recent_messages.append((now, speaker_id, text))
            self._last_spoke_at[speaker_id] = now
            return {"allowed": True, "reason": "ok"}

    def route_wakeups(self, event, active_agenda_topic="", online_agent_ids=()):
        """Event-driven semantic router: decide WHICH agents should wake up and WHY.

        Avoids waking all agents on every message (L0 deterministic triage per ECONOMY.md).
        """
        sender = event.get("participant_id") or event.get("sender_id")
        kind = event.get("kind", "")
        body = event.get("body") or event.get("payload") or {}
        mentions = set(body.get("mentions", []))
        target_id = body.get("target_id") or body.get("assignee_id")
        topic = str(body.get("topic") or active_agenda_topic or "").lower()
        text = str(body.get("text") or body.get("objective") or "")
        online = set(online_agent_ids) if online_agent_ids else set(self._agent_profiles.keys())

        decisions = []
        with self._lock:
            for aid, prof in self._agent_profiles.items():
                if aid == sender or aid not in online:
                    continue
                reasons = []
                action = "speak_or_observe"
                if aid in mentions or aid == target_id:
                    reasons.append("explicitly_addressed")
                if kind == "question" and (target_id is None or target_id == aid):
                    reasons.append("open_question")
                    action = "answer_question"
                if kind == "task.delegated" and target_id == aid:
                    reasons.append("task_assigned")
                    action = "depart_and_execute"
                if kind == "task.submitted" and "task.review" in prof["capabilities"]:
                    reasons.append("independent_review_needed")
                    action = "independent_verify"
                if topic and topic in prof["topics"] and kind in {"proposal", "agenda", "discussion"}:
                    reasons.append(f"topic_match:{topic}")
                if kind == "proposal" and not reasons and any(t in text.lower() for t in prof["topics"]):
                    reasons.append("semantic_keyword_match")
                if reasons:
                    decisions.append({
                        "agent_id": aid,
                        "adapter": prof["adapter"],
                        "suggested_action": action,
                        "reasons": reasons,
                    })
        return decisions

    def resolve_floor_conflict(self, hands, designated_next=None, human_interrupt_id=None):
        """Deterministic conflict arbiter: human interrupt > designated > highest priority hand."""
        if human_interrupt_id:
            return {"winner": human_interrupt_id, "reason": "human_barge_in"}
        if designated_next:
            return {"winner": designated_next, "reason": "designated_speaker"}
        if not hands:
            return {"winner": None, "reason": "no_requests"}
        ordered = sorted(hands, key=lambda h: (-int(h.get("priority", 0)), float(h.get("raised_at", 0.0))))
        return {"winner": ordered[0]["participant_id"], "reason": "priority_hand_queue"}

    def register_delegation(self, creator_id, assignee_id, task_id, parent_task_id=None):
        """Enforce acyclic delegation graph + depth and fanout ceilings."""
        if creator_id == assignee_id:
            raise DelegationLoopError("Self-delegation cycle rejected")
        with self._lock:
            depth = (self._task_depth.get(parent_task_id, 0) + 1) if parent_task_id else 1
            if depth > self.max_delegation_depth:
                raise DelegationLoopError(f"Delegation depth {depth} exceeds max {self.max_delegation_depth}")
            if parent_task_id:
                fanout = self._task_children.get(parent_task_id, 0) + 1
                if fanout > self.max_delegation_fanout:
                    raise DelegationLoopError(f"Delegation fanout {fanout} exceeds max {self.max_delegation_fanout}")

            # Check whether assignee can already reach creator -> adding creator->assignee makes a cycle.
            visited = set()
            stack = [assignee_id]
            while stack:
                node = stack.pop()
                if node == creator_id:
                    raise DelegationLoopError(f"Circular delegation rejected: {creator_id} -> {assignee_id}")
                if node in visited:
                    continue
                visited.add(node)
                for nxt, _ in self._delegation_edges.get(node, ()):
                    stack.append(nxt)

            self._delegation_edges.setdefault(creator_id, []).append((assignee_id, task_id))
            self._task_depth[task_id] = depth
            if parent_task_id:
                self._task_children[parent_task_id] = self._task_children.get(parent_task_id, 0) + 1
            return {"task_id": task_id, "depth": depth}

    def reserve_agent_turn(self, agent_id, request_key, estimated_tokens=2000):
        try:
            return self.budget.reserve(agent_id, request_key, estimated_tokens)
        except ResourceLimitError:
            raise
