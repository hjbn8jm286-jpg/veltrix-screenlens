"""JSON-line host for the native V-Lens macOS app.

Talks to the vendored UNIVERSAL CONGRESS Python engine. Does not invent
congress state. Missing ecosystem adapters are reported as unavailable.
production_clearance=false · live_market=0 · native_vid=false
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from . import LIVE_MARKET, PRODUCTION_CLEARANCE
from .adapters.bridge_exec import probe_bridge
from .adapters.meeting_service import MeetingServiceAdapter
from .adapters.opera import OperaMeetHandoff
from .adapters.cross_bridge import LoopbackBridge, PeerClient, probe_peer_transport
from .adapters.native_vid import NativeVIDClient, configured_endpoint
from .mac_services import start_bridge, start_meeting, start_vid, status as mac_service_status
from .media_live import verify_live_multitrack
from .adapters.prisma_formal import diagnose_formal_prisma, discover_prisma_root
from .local_passport import LocalPassportStore
from .media_tracks import MediaTrackRegistry

from .engine import CongressError
from .identity import AUTH_CLASS, AUTH_NOT, KIND_STATUS, CapabilityStatus, SubjectKind
from .persona_congress import PersonaCongressHub
from .phase5 import Phase5Engine
from .phase6 import Phase6Engine
from .phase_acceptance import accepted_status, run_phase_acceptance
from .prometheus import ExecutorKind, PrometheusEngine
from .spectrum_congress import RIGHTS, MediaCapability, SpectrumCongress

PIN_PATH = Path(__file__).resolve().parent / "PIN.json"
HOST_PROTOCOL = "vlens-uc-host-1"


def _require_explicit_bool(args: dict[str, Any], key: str) -> bool:
    if key not in args:
        raise CongressError("GATE", f"{key} must be an explicit decision")
    value = args[key]
    if not isinstance(value, bool):
        raise CongressError("GATE", f"{key} must be an explicit boolean decision")
    return value


def _require_present(args: dict[str, Any], key: str, message: str) -> Any:
    if key not in args or args[key] in (None, "", [], {}):
        raise CongressError("GATE", message)
    return args[key]


def default_store_root() -> Path:
    env = os.environ.get("VLENS_CONGRESS_ROOT")
    if env:
        return Path(env)
    return Path.home() / "Library/Application Support/ClassroomLens/UniversalCongress"


def _pin() -> dict[str, Any]:
    if PIN_PATH.is_file():
        return json.loads(PIN_PATH.read_text(encoding="utf-8"))
    return {"commit": "unknown", "branch": "unknown"}


def _jsonable(value: Any) -> Any:
    if hasattr(value, "value") and not isinstance(value, (str, bytes, dict, list)):
        try:
            return value.value
        except Exception:
            pass
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return _jsonable(asdict(value))
    return value


class NativeCongressHost:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root or default_store_root())
        self.root.mkdir(parents=True, exist_ok=True)
        self.hub = PersonaCongressHub.cold_load(self.root / "persona")
        self.spectrum = SpectrumCongress(self.root / "spectrum")
        self._load_spectrum()
        self.prometheus: dict[str, PrometheusEngine] = {}
        self.phase5 = Phase5Engine(
            self.root / "phase5",
            principals=self.hub.ids.principals,
            congress_freeze=self._congress_frozen,
            congress_members=self._congress_member_ids,
        )
        self.phase6 = Phase6Engine(
            self.root / "phase6",
            principals=self.hub.ids.principals,
            congress_freeze=self._congress_frozen,
        )
        self.passports = LocalPassportStore(self.root / "passports", self.hub.ids)
        self.media_tracks = MediaTrackRegistry(self.root / "media_tracks")
        self.loopback = LoopbackBridge()
        self.native_vid = NativeVIDClient(configured_endpoint(self.root))
        self.opera = OperaMeetHandoff(self.root / "opera")
        self.operator_id: Optional[str] = None
        self.selected_congress: Optional[str] = None
        self._load_session()
        self._reload_prometheus()

    def _congress_frozen(self, congress_id: str) -> bool:
        eng = self.hub.congresses.get(congress_id)
        return bool(eng and eng.axes.freeze.value == "frozen")

    def _congress_member_ids(self, congress_id: str) -> set[str]:
        eng = self.hub.congresses.get(congress_id)
        return set(eng.members) if eng else set()

    def _session_path(self) -> Path:
        return self.root / "native_session.json"

    def _load_session(self) -> None:
        path = self._session_path()
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        op = data.get("operator_id")
        if op and op in self.hub.ids.principals and not self.hub.ids.principals[op].revoked:
            self.operator_id = op
        selected = data.get("selected_congress")
        if selected and selected in self.hub.congresses:
            self.selected_congress = selected
        elif self.hub.congresses:
            self.selected_congress = next(iter(self.hub.congresses))

    def _save_session(self) -> None:
        payload = {
            "operator_id": self.operator_id,
            "selected_congress": self.selected_congress,
            "production_clearance": False,
            "live_market": 0,
            "native_vid": False,
        }
        self._session_path().write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _load_spectrum(self) -> None:
        path = self.root / "spectrum" / "spectrum_state.json"
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        from .spectrum_congress import FileSubjectRecord, TopicSpace

        for eid, rec in (data.get("files") or {}).items():
            self.spectrum.files[eid] = FileSubjectRecord(
                entity_id=rec["entity_id"],
                owner_entity_id=rec["owner_entity_id"],
                container_ref=rec["container_ref"],
                capabilities=list(rec.get("capabilities") or []),
                awake=bool(rec.get("awake")),
                enabled=bool(rec.get("enabled")),
                meeting_id=rec.get("meeting_id"),
                state=rec.get("state") or "dormant",
                auth_generation=int(rec.get("auth_generation") or 1),
                revoked_creds=list(rec.get("revoked_creds") or []),
                is_attachment_upload=False,
            )
        for tid, topic in (data.get("topics") or {}).items():
            self.spectrum.topics[tid] = TopicSpace(
                topic_id=topic["topic_id"],
                meeting_id=topic["meeting_id"],
                members=set(topic.get("members") or []),
                generation=int(topic.get("generation") or 1),
            )
        self.spectrum.grants = {
            subject: {part: int(rights) for part, rights in parts.items()}
            for subject, parts in (data.get("grants") or {}).items()
        }
        self.spectrum.revoked_tokens = set(data.get("revoked_tokens") or [])
        self.spectrum.frozen_meetings = set(data.get("frozen_meetings") or [])

    def _reload_prometheus(self) -> None:
        for cid, eng in self.hub.congresses.items():
            promo_root = self.root / "prometheus" / cid
            engine = PrometheusEngine(eng, promo_root)
            state = promo_root / "prometheus_state.json"
            if state.is_file():
                self._restore_prometheus(engine, json.loads(state.read_text(encoding="utf-8")))
            self.prometheus[cid] = engine

    def _restore_prometheus(self, engine: PrometheusEngine, data: dict[str, Any]) -> None:
        from .prometheus import Decision, DeliveryArtifact, PrismaContract, VerifyRecord, WorkflowNode, WorkflowNodeKind

        for did, raw in (data.get("decisions") or {}).items():
            engine.decisions[did] = Decision(**raw)
        for cid, raw in (data.get("contracts") or {}).items():
            engine.contracts[cid] = PrismaContract(**raw)
        for aid, raw in (data.get("artifacts") or {}).items():
            engine.artifacts[aid] = DeliveryArtifact(**raw)
        for vid, raw in (data.get("verifications") or {}).items():
            engine.verifications[vid] = VerifyRecord(**raw)
        for nid, raw in (data.get("workflows") or {}).items():
            kind = raw.get("kind")
            engine.workflows[nid] = WorkflowNode(
                node_id=raw["node_id"],
                kind=WorkflowNodeKind(kind) if not isinstance(kind, WorkflowNodeKind) else kind,
                task_ids=list(raw.get("task_ids") or []),
                depends_on=list(raw.get("depends_on") or []),
                condition=raw.get("condition"),
                max_retries=int(raw.get("max_retries") or 1),
                timeout_s=float(raw.get("timeout_s") or 60.0),
                source_decision=raw.get("source_decision") or "",
            )
        engine.vhub_refs = dict(data.get("vhub_refs") or {})
        engine.writebacks = list(data.get("writebacks") or [])

    def _require_operator(self) -> str:
        if not self.operator_id or self.operator_id not in self.hub.ids.principals:
            raise CongressError("NO_OPERATOR", "register and select a local operator first")
        principal = self.hub.ids.principals[self.operator_id]
        if principal.revoked:
            raise CongressError("REVOKED", "operator revoked")
        return self.operator_id

    def _proof(self, entity_id: Optional[str] = None):
        eid = entity_id or self._require_operator()
        return self.hub.attest(eid)

    def _congress(self, congress_id: Optional[str] = None):
        cid = congress_id or self.selected_congress
        if not cid or cid not in self.hub.congresses:
            raise CongressError("NOT_FOUND", "no selected congress")
        return cid, self.hub.congresses[cid]

    def _admin_of(self, congress_id: str) -> str:
        eng = self.hub.congresses[congress_id]
        assert eng.charter is not None
        operator = self._require_operator()
        if operator in eng.charter.administrators:
            return operator
        raise CongressError("UNAUTHORIZED", "operator is not a congress administrator")

    def persist(self) -> None:
        self.hub.persist_all()
        self.spectrum.persist()
        for engine in self.prometheus.values():
            engine.persist()
        self.phase5.persist()
        self.phase6.persist()
        self._save_session()

    def flags(self) -> dict[str, Any]:
        self.native_vid.endpoint = configured_endpoint(self.root)
        vid = self.native_vid.probe()
        peer = probe_peer_transport()
        mac = mac_service_status(self.root)
        bridge_probe = probe_bridge(self.root)
        media_ready = bool(mac.get("media_live", {}).get("ok")) and bool(mac.get("meeting", {}).get("ok"))
        bridge_ready = bool(mac.get("bridge_live", {}).get("ok")) and bool(mac.get("bridge", {}).get("ok"))
        local_vid_ready = bool(mac.get("vid_live", {}).get("ok")) and bool(mac.get("vid", {}).get("ok"))
        remote_vid_ready = bool(vid.get("native_vid")) and bool(vid.get("reachable")) and not str(vid.get("endpoint") or "").startswith("http://127.0.0.1:7791")
        vid_ready = local_vid_ready or remote_vid_ready
        return {
            "production_clearance": bool(PRODUCTION_CLEARANCE),
            "live_market": int(LIVE_MARKET),
            "native_vid": bool(vid_ready),
            "auth_class": "native-vid" if vid_ready else (vid.get("auth_class") or AUTH_CLASS),
            "auth_not": "" if vid_ready else AUTH_NOT,
            "local_passport": "local-ed25519-attest",
            "phase5_started": True,
            "phase5_status": accepted_status(self.root, "phase5"),
            "phase6_started": True,
            "phase6_status": accepted_status(self.root, "phase6"),
            "media_multi_track": "LOCAL_READY" if media_ready else "PARTIAL",
            "bridge_cross_system": "LOCAL_READY" if bridge_ready else bridge_probe.get("local_status") or "not_started",
            "bridge_remote_wan": bridge_probe.get("remote_wan") or "awaiting_user_config",
            "native_vid_remaining": "" if vid_ready else (vid.get("remaining") or ""),
            "platform": "macos",
            "remote_livekit": "not_configured",
            "formal_veritas": False,
            "prisma_compat_marker": "PRISMA_COMPAT_ADAPTER_NOT_FORMAL_INTEGRATION",
            "host_protocol": HOST_PROTOCOL,
            "engine_pin": _pin(),
        }

    def probes(self) -> dict[str, Any]:
        meeting = MeetingServiceAdapter().health()
        formal = diagnose_formal_prisma()
        vhub_journal_hint = Path.home() / "Veltrix-Workspace"
        bridge = probe_bridge(self.root)
        bridge["loopback"] = self.loopback.status()
        bridge["peer_transport"] = probe_peer_transport()
        vid = self.native_vid.probe()
        return {
            "meeting_service": {
                "ok": bool(meeting.get("ok")),
                "detail": meeting,
                "note": "Host MeetingService health probe; absence is recorded, not simulated.",
            },
            "formal_prisma": formal,
            "vhub": {
                "status": "journal_local",
                "workspace_exists": vhub_journal_hint.is_dir(),
                "note": "PROMETHEUS local loop can record a VHub-labelled journal; Hub MCP authority is not claimed unless separately wired.",
            },
            "bridge": bridge,
            "native_vid": vid,
            "opera": self.opera.status(),
            "mac_services": mac_service_status(self.root),
        }

    def snapshot(self) -> dict[str, Any]:
        congresses = []
        for cid, eng in self.hub.congresses.items():
            charter = None
            if eng.charter is not None:
                charter = asdict(eng.charter)
                charter["fingerprint"] = eng.charter.fingerprint()
            members = []
            for eid, member in eng.members.items():
                principal = self.hub.ids.principals.get(eid)
                auth = eng.auths.get(eid)
                members.append(
                    {
                        "entity_id": eid,
                        "display": member.display,
                        "kind": None if principal is None else principal.kind.value,
                        "exited": member.exited_at is not None,
                        "history_retained": member.history_retained,
                        "scopes": list(auth.scopes) if auth else [],
                        "revoked": bool(auth.revoked) if auth else False,
                        "generation": auth.generation if auth else None,
                        "identity_is_permission": False,
                    }
                )
            promo = self.prometheus.get(cid)
            congresses.append(
                {
                    "congress_id": cid,
                    "domain_id": eng.domain_id,
                    "runtime_id": eng.runtime_id,
                    "lifecycle": eng.axes.lifecycle.value,
                    "activity": eng.axes.activity.value,
                    "freeze": eng.axes.freeze.value,
                    "session": eng.session,
                    "media_room": eng.media_room,
                    "budget_reserved": eng.budget_reserved,
                    "budget_spent": eng.budget_spent,
                    "charter": charter,
                    "members": members,
                    "topics": {
                        tid: {
                            "topic_id": t.topic_id,
                            "title": t.title,
                            "state": t.state.value,
                            "resolution": t.resolution,
                        }
                        for tid, t in eng.axes.topics.items()
                    },
                    "tasks": {
                        kid: {
                            "task_id": t.task_id,
                            "title": t.title,
                            "state": t.state.value,
                            "result": t.result,
                            "settled": t.settled,
                        }
                        for kid, t in eng.axes.tasks.items()
                    },
                    "checkpoint": None if eng.checkpoint is None else asdict(eng.checkpoint),
                    "subject": None if cid not in self.hub.subjects else asdict(self.hub.subjects[cid]),
                    "evidence_tail": eng.evidence[-20:],
                    "prometheus": None
                    if promo is None
                    else {
                        "decisions": {k: asdict(v) for k, v in promo.decisions.items()},
                        "contracts": {k: asdict(v) for k, v in promo.contracts.items()},
                        "artifacts": {k: asdict(v) for k, v in promo.artifacts.items()},
                        "verifications": {k: asdict(v) for k, v in promo.verifications.items()},
                        "writebacks": promo.writebacks[-20:],
                        "partial": promo.PARTIAL,
                    },
                }
            )
        principals = [p.public_record() | {"display": p.display} for p in self.hub.ids.principals.values()]
        envelopes = []
        for env in self.spectrum.envelopes:
            envelopes.append(
                {
                    "envelope_id": env.envelope_id,
                    "speaker": env.speaker,
                    "audience_rule": env.audience_rule,
                    "audience": env.audience,
                    "topic_id": env.topic_id,
                    "recipients": sorted(env.ciphertext_for),
                    "denied": env.denied,
                    "plaintext_in_snapshot": False,
                }
            )
        return {
            "flags": self.flags(),
            "store_root": str(self.root),
            "operator_id": self.operator_id,
            "selected_congress": self.selected_congress,
            "principals": principals,
            "kind_status": {k.value: v.value for k, v in KIND_STATUS.items()},
            "congresses": congresses,
            "representations": [asdict(g) for g in self.hub.reps.values()],
            "messages": [asdict(m) for m in self.hub.messages[-40:]],
            "cross_domain": self.hub.cross_domain_status(),
            "spectrum": {
                "files": {k: asdict(v) for k, v in self.spectrum.files.items()},
                "grants": self.spectrum.grants,
                "topics": {
                    k: {
                        "topic_id": v.topic_id,
                        "meeting_id": v.meeting_id,
                        "members": sorted(v.members),
                        "generation": v.generation,
                    }
                    for k, v in self.spectrum.topics.items()
                },
                "envelopes": envelopes,
                "derived": [asdict(a) for a in self.spectrum.derived],
                "partial": self.spectrum.PARTIAL,
                "rights_bits": RIGHTS,
            },
            "probes": self.probes(),
            "phase5": self._phase5_snapshot(),
            "phase6": self._phase6_snapshot(),
            "opera": self.opera.status(),
            "passports": self.passports.snapshot(),
            "media_tracks": self.media_tracks.diagnostics(),
            "unimplemented": [
                {"id": "phase5", "status": self.flags()["phase5_status"], "detail": "Mac acceptance covers COMPOSITIO / SUCCESSIO / GENESIS / CERTAMEN; not production clearance"},
                {"id": "phase6", "status": self.flags()["phase6_status"], "detail": "Mac acceptance covers COGNITIO PLURALIS / decision review / shared cognition; not production clearance"},
                {"id": "native_vid", "status": "true" if self.flags()["native_vid"] else "false", "detail": self.flags().get("native_vid_remaining") or "configured Native V-ID endpoint"},
                {"id": "composite_subject", "status": self.flags()["phase5_status"], "detail": "Phase 5 COMPOSITIO records; Phase 2 kind register still refuses bare composite"},
                {"id": "phase2_file_kind", "status": KIND_STATUS[SubjectKind.FILE].value, "detail": "SPECTRUM file subjects are a separate Phase 3 record"},
                {"id": "media_multi_track", "status": self.flags()["media_multi_track"], "detail": "LOCAL_READY only after a live local multi-track room is verified"},
                {"id": "bridge_cross_system", "status": self.flags()["bridge_cross_system"]},
                {"id": "production_clearance", "status": "false"},
            ],
            "empty": not self.hub.congresses and not self.hub.ids.principals,
        }

    def handle(self, op: str, args: dict[str, Any]) -> Any:
        if op in {"ping", "status"}:
            return {"ok": True, "protocol": HOST_PROTOCOL, "flags": self.flags()}
        if op == "snapshot":
            return self.snapshot()
        if op == "select_congress":
            cid = args["congress_id"]
            if cid not in self.hub.congresses:
                raise CongressError("NOT_FOUND", "congress")
            self.selected_congress = cid
            self.persist()
            return {"selected_congress": cid}
        if op == "register_subject":
            kind = SubjectKind(args["kind"])
            rec = self.hub.register_subject(
                kind,
                args["display"],
                scopes=tuple(args.get("scopes") or ("participate", "task")),
                budget_units=int(args.get("budget_units") or 10),
                isolation=str(args.get("isolation") or ""),
            )
            if self.operator_id is None and kind == SubjectKind.HUMAN:
                self.operator_id = rec["entity_id"]
            self.persist()
            return rec
        if op == "classify_isolation":
            eid = args["entity_id"]
            if eid not in self.hub.ids.principals:
                raise CongressError("NOT_FOUND", "principal")
            principal = self.hub.ids.classify_isolation(eid, str(args.get("isolation") or ""))
            self.persist()
            return principal.public_record()
        if op == "set_operator":
            eid = args["entity_id"]
            if eid not in self.hub.ids.principals:
                raise CongressError("NOT_FOUND", "principal")
            proof = self.hub.attest(eid)
            self.hub.require_proof(proof)
            self.operator_id = eid
            self.persist()
            return {"operator_id": eid, "auth_class": AUTH_CLASS, "native_vid": False}
        if op == "create_congress":
            proof = self._proof()
            created = self.hub.create_congress(
                proof,
                mission=args["mission"],
                template=args.get("template") or "single_admin",
            )
            self.selected_congress = created["congress_id"]
            self._reload_prometheus()
            self.persist()
            return created
        if op == "join_congress":
            cid = args.get("congress_id") or self.selected_congress
            joiner = args["entity_id"]
            admin = self._admin_of(cid)
            out = self.hub.join_congress(cid, self._proof(joiner), self._proof(admin))
            self.persist()
            return out
        if op == "open_session":
            cid, eng = self._congress(args.get("congress_id"))
            actor = self._admin_of(cid) if self.operator_id in (eng.charter.administrators if eng.charter else []) else self._require_operator()
            out = eng.open_session(actor, media_room=args.get("media_room"))
            self.persist()
            return out
        if op == "close_session":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.close_session(self._require_operator())
            self.persist()
            return out
        if op == "sleep":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.sleep(self._admin_of(cid))
            self.persist()
            return out
        if op == "wake":
            cid, eng = self._congress(args.get("congress_id"))
            nonce = args.get("event_nonce") or os.urandom(8).hex()
            out = eng.wake(self._admin_of(cid), nonce)
            out["event_nonce"] = nonce
            self.persist()
            return out
        if op == "hibernate":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.hibernate(self._admin_of(cid))
            self.persist()
            return out
        if op == "restore":
            cid, eng = self._congress(args.get("congress_id"))
            fp = None if eng.charter is None else eng.charter.fingerprint()
            out = eng.restore(self._admin_of(cid), expected_charter_fp=fp)
            self.persist()
            return out
        if op == "freeze":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.freeze(self._admin_of(cid))
            self.spectrum.freeze_meeting(cid)
            self.persist()
            return out
        if op == "thaw":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.thaw(self._admin_of(cid), governance_approved=bool(args.get("governance_approved", True)))
            self.spectrum.frozen_meetings.discard(cid)
            self.persist()
            return out
        if op == "archive":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.archive(self._admin_of(cid))
            self.persist()
            return out
        if op == "resolve_topic":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.discuss_and_resolve(self._require_operator(), args["title"], args["resolution"])
            self.persist()
            return out
        if op == "create_task":
            cid, eng = self._congress(args.get("congress_id"))
            out = eng.create_task(self._require_operator(), args["title"])
            self.persist()
            return out
        if op == "convene":
            proof = self._proof()
            out = self.hub.convene(
                proof,
                trigger=args["trigger"],
                mission=args["mission"],
                target_visibility=list(args.get("target_visibility") or []),
            )
            self.selected_congress = out["congress_id"]
            self._reload_prometheus()
            self.persist()
            return out
        if op == "grant_representation":
            cid = args.get("congress_id") or self.selected_congress
            grant = self.hub.grant_representation(
                self._proof(self._admin_of(cid)),
                cid,
                args["representative_entity_id"],
                scope=list(args.get("scope") or ["speak", "request"]),
                disclosable=list(args.get("disclosable") or ["public_summary"]),
                decision_power=list(args.get("decision_power") or []),
                ttl_s=int(args.get("ttl_s") or 3600),
            )
            self.persist()
            return grant
        if op == "revoke_representation":
            cid = args.get("congress_id") or self.selected_congress
            out = self.hub.revoke_representation(self._proof(self._admin_of(cid)), args["grant_id"])
            self.persist()
            return out
        if op == "spectrum_register_file":
            rec = self.spectrum.register_file_subject(
                entity_id=args["entity_id"],
                owner_entity_id=args.get("owner_entity_id") or self._require_operator(),
                container_ref=args["container_ref"],
                capabilities=list(args.get("capabilities") or ["read_projection"]),
                is_attachment_upload=bool(args.get("is_attachment_upload", False)),
            )
            self.persist()
            return asdict(rec)
        if op == "spectrum_wake_file":
            self.spectrum.wake(args["entity_id"], args.get("actor") or self._require_operator())
            self.persist()
            return asdict(self.spectrum.files[args["entity_id"]])
        if op == "spectrum_set_grant":
            rights = args.get("rights")
            if isinstance(rights, str):
                rights = RIGHTS[rights]
            self.spectrum.set_grant(args["subject"], args["partition"], int(rights), via=args.get("via") or "owner")
            self.persist()
            return {"subject": args["subject"], "partition": args["partition"], "rights": int(rights)}
        if op == "spectrum_clear_grant":
            self.spectrum.clear_grant(args["subject"], args["partition"])
            self.persist()
            return {"cleared": True}
        if op == "spectrum_autonomia":
            out = self.spectrum.autonomia_apply(
                owner_ceiling_partitions=set(args.get("owner_ceiling_partitions") or ["public"]),
                partition=args["partition"],
                subject=args["subject"],
                kind=args.get("kind") or "owner_rule",
                model_approve=bool(args.get("model_approve", True)),
                rights=int(args.get("rights") or RIGHTS["READ"]),
            )
            self.persist()
            return out
        if op == "spectrum_disclose":
            env = self.spectrum.disclose(
                speaker=args.get("speaker") or self._require_operator(),
                plaintext=args["plaintext"],
                audience_rule=args.get("audience_rule") or "subjects",
                audience=list(args.get("audience") or []),
                authorized=set(args.get("authorized") or args.get("audience") or []),
                topic_id=args.get("topic_id"),
                chair=args.get("chair"),
            )
            self.persist()
            return {
                "envelope_id": env.envelope_id,
                "recipients": sorted(env.ciphertext_for),
                "denied": env.denied,
                "plaintext_in_result": False,
            }
        if op == "spectrum_open":
            text = self.spectrum.open_envelope(args["envelope_id"], args["subject"])
            return {"envelope_id": args["envelope_id"], "subject": args["subject"], "plaintext": text}
        if op == "spectrum_receive":
            return self.spectrum.receive_request(args["entity_id"], args["partition"], args["requester"])
        if op == "spectrum_media_check":
            return self.spectrum.check_media(args["subject"], MediaCapability(args["capability"]))
        if op == "prometheus_propose":
            cid, eng = self._congress(args.get("congress_id"))
            promo = self.prometheus[cid]
            topic_id = args.get("topic_id")
            if not topic_id:
                resolved = eng.discuss_and_resolve(
                    self._require_operator(),
                    args.get("title") or args["goal"],
                    args.get("resolution") or args["goal"],
                )
                topic_id = resolved["topic_id"]
            decision = promo.propose_decision(
                self._require_operator(),
                topic_id,
                rationale=args.get("rationale") or args["goal"],
                goal=args["goal"],
                acceptance=args.get("acceptance") or "independent_hash_verify",
                budget_cap=int(args.get("budget_cap") or 0),
            )
            self.persist()
            return asdict(decision) | {"topic_id": topic_id}
        if op == "prometheus_approve":
            cid, _ = self._congress(args.get("congress_id"))
            decision = self.prometheus[cid].approve_decision(self._admin_of(cid), args["decision_id"])
            self.persist()
            return asdict(decision)
        if op == "prometheus_draft_contract":
            cid, _ = self._congress(args.get("congress_id"))
            probes = self.probes()
            prisma_tip = "unavailable"
            if probes["formal_prisma"]["prisma_root_exists"]:
                try:
                    import subprocess

                    prisma_tip = subprocess.check_output(
                        ["git", "-C", str(discover_prisma_root()), "rev-parse", "--short", "HEAD"],
                        text=True,
                    ).strip()
                except Exception:
                    prisma_tip = "unreadable"
            contract = self.prometheus[cid].draft_contract(
                args["decision_id"],
                delegator=args.get("delegator") or self._admin_of(cid),
                executor=args["executor"],
                executor_kind=ExecutorKind(args.get("executor_kind") or "deterministic_program"),
                task_body=args["task_body"],
                info_scopes=list(args.get("info_scopes") or ["public"]),
                resource_limit=int(args.get("resource_limit") or 0),
                prisma_tip=prisma_tip,
            )
            self.persist()
            return asdict(contract) | {
                "formal_prisma": probes["formal_prisma"]["status"],
                "prisma_tip": prisma_tip,
            }
        if op == "prometheus_approve_contract":
            cid, _ = self._congress(args.get("congress_id"))
            contract = self.prometheus[cid].approve_contract(self._admin_of(cid), args["contract_id"])
            self.persist()
            return asdict(contract)
        if op == "prometheus_execute":
            cid, _ = self._congress(args.get("congress_id"))
            artifact = self.prometheus[cid].execute_deterministic(args.get("actor") or self._require_operator(), args["contract_id"])
            self.persist()
            return asdict(artifact) | {"cross_system": False, "environment": "local"}
        if op == "prometheus_verify":
            cid, _ = self._congress(args.get("congress_id"))
            rec = self.prometheus[cid].verify_independent(args["verifier"], args["artifact_id"])
            self.persist()
            return asdict(rec)
        if op == "prometheus_writeback":
            cid, _ = self._congress(args.get("congress_id"))
            entry = self.prometheus[cid].writeback(
                self._require_operator(),
                decision_id=args["decision_id"],
                artifact_id=args["artifact_id"],
                verify_id=args["verify_id"],
                resource_spent=int(args.get("resource_spent") or 0),
            )
            self.persist()
            return entry
        if op == "refuse_string_vid":
            from .identity import refuse_string_as_vid

            return refuse_string_as_vid(args.get("candidate") or "")
        if op == "phase5_grant_capability":
            out = self.phase5.grant_capability(
                args.get("provider") or self._require_operator(),
                args["consumer"],
                args["capability"],
                ttl_s=int(args.get("ttl_s") or 3600),
                congress_id=args.get("congress_id") or self.selected_congress,
            )
            self.persist()
            return out
        if op == "phase5_revoke_capability":
            out = self.phase5.revoke_capability(args["grant_id"])
            self.persist()
            return out
        if op == "phase5_compose":
            members = list(args.get("members") or [])
            declared = list(_require_present(args, "declared_capabilities", "declared_capabilities must be chosen explicitly"))
            delegations = dict(_require_present(args, "member_delegations", "member_delegations must be chosen explicitly"))
            if "budget_reserved" not in args:
                raise CongressError("GATE", "budget_reserved must be chosen explicitly")
            out = self.phase5.compose(
                members=members,
                kind=args.get("kind") or "task",
                mission=args["mission"],
                representative=args.get("representative") or (members[0] if members else self._require_operator()),
                declared_capabilities=declared,
                member_delegations=delegations,
                budget_reserved=int(args["budget_reserved"]),
                domain_id=args.get("domain_id") or "",
                parent_composite_id=args.get("parent_composite_id"),
                congress_id=args.get("congress_id") or self.selected_congress,
            )
            self.persist()
            return out
        if op == "phase5_invoke":
            out = self.phase5.invoke_composite(
                args["composite_id"],
                args.get("actor") or self._require_operator(),
                args["capability"],
                owner_grant=_require_explicit_bool(args, "owner_grant"),
                domain_allows=_require_explicit_bool(args, "domain_allows"),
                runtime_allows=_require_explicit_bool(args, "runtime_allows"),
                congress_id=args.get("congress_id") or self.selected_congress,
                cost=int(args.get("cost") or 0),
            )
            self.persist()
            return out
        if op == "phase5_separate":
            out = self.phase5.separate_composite(
                args["composite_id"],
                args.get("actor") or self._require_operator(),
                settle_budget=_require_explicit_bool(args, "settle_budget"),
                congress_id=args.get("congress_id") or self.selected_congress,
            )
            self.persist()
            return out
        if op == "phase5_separation_blockers":
            return {"composite_id": args["composite_id"], "blockers": self.phase5.separation_blockers(args["composite_id"])}
        if op == "phase5_composite_task":
            if args.get("action") == "complete":
                self.phase5.complete_composite_task(args["composite_id"], args["task_id"])
            else:
                self.phase5.add_composite_task(args["composite_id"], args["task_id"])
            self.persist()
            return {"composite_id": args["composite_id"], "blockers": self.phase5.separation_blockers(args["composite_id"])}
        if op == "phase5_composite_obligation":
            self.phase5.add_composite_obligation(args["composite_id"], args["obligation"])
            self.persist()
            return {"composite_id": args["composite_id"], "blockers": self.phase5.separation_blockers(args["composite_id"])}
        if op == "phase5_succession_propose":
            mode = str(_require_present(args, "mode", "succession mode must be chosen explicitly"))
            items = list(_require_present(args, "items", "authorized succession items must be chosen explicitly"))
            out = self.phase5.propose_succession(
                mode=mode,
                sources=list(args.get("sources") or []),
                targets=list(args.get("targets") or []),
                items=items,
                proposer=args.get("proposer") or self._require_operator(),
                congress_id=args.get("congress_id") or self.selected_congress,
                same_subject_runtime_change=bool(args.get("same_subject_runtime_change", False)),
            )
            self.persist()
            return out
        if op == "phase5_succession_advance":
            case_id = args["case_id"]
            step = args["step"]
            if step == "provenance":
                out = self.phase5.verify_succession_provenance(
                    case_id,
                    rights_ok=_require_explicit_bool(args, "rights_ok"),
                    conflict=_require_explicit_bool(args, "conflict") if "conflict" in args else False,
                )
            elif step == "approve":
                out = self.phase5.approve_succession(case_id, args.get("actor") or self._require_operator())
            elif step == "accept":
                if "actor" not in args:
                    raise CongressError("GATE", "acceptance actor must be chosen explicitly")
                out = self.phase5.accept_succession(case_id, args["actor"])
            elif step == "isolate":
                if "payload" not in args:
                    raise CongressError("GATE", "isolated handoff payload must be supplied explicitly")
                out = self.phase5.isolate_handoff(case_id, dict(args.get("payload") or {}))
            elif step == "verify":
                if "verifier" not in args:
                    raise CongressError("GATE", "independent verifier must be chosen explicitly")
                out = self.phase5.verify_handoff(case_id, args["verifier"])
            elif step == "switch":
                out = self.phase5.switch_succession(case_id)
            elif step == "revoke_old":
                out = self.phase5.revoke_old_succession_grants(case_id)
            elif step == "rollback":
                out = self.phase5.rollback_succession(case_id)
            else:
                raise CongressError("STEP", step)
            self.persist()
            return out
        if op == "phase5_genesis_propose":
            if "budget_reserved" not in args:
                raise CongressError("GATE", "genesis budget_reserved must be chosen explicitly")
            out = self.phase5.propose_genesis(
                congress_id=args.get("congress_id") or self.selected_congress or "",
                proposer=args.get("proposer") or self._require_operator(),
                kind=args["kind"],
                display=args["display"],
                relation=args.get("relation") or "delegated",
                parent_delegation=list(args.get("parent_delegation") or ["participate"]),
                budget_reserved=int(args["budget_reserved"]),
                parent_genesis_id=args.get("parent_genesis_id"),
                isolation=str(args.get("isolation") or ""),
            )
            self.persist()
            return out
        if op == "phase5_genesis_advance":
            case_id = args["case_id"]
            step = args["step"]
            if step == "approve":
                out = self.phase5.approve_genesis(
                    case_id,
                    args.get("admin") or self._require_operator(),
                    constitution_allows=_require_explicit_bool(args, "constitution_allows"),
                )
            elif step == "reserve":
                if "available" not in args:
                    raise CongressError("GATE", "available budget must be entered explicitly")
                out = self.phase5.reserve_genesis_budget(case_id, available=int(args["available"]))
            elif step == "register":
                case = self.phase5.geneses[case_id]
                kind_map = {
                    "agent": SubjectKind.AGENT,
                    "project": SubjectKind.PROJECT,
                    "application": SubjectKind.APPLICATION,
                    "plugin": SubjectKind.PLUGIN,
                    "federation_domain": SubjectKind.FEDERATION_DOMAIN,
                    "congress": SubjectKind.CONGRESS,
                }
                if case.kind == "file":
                    file_id = args.get("entity_id") or f"file_{case.case_id}"
                    self.spectrum.register_file_subject(
                        entity_id=file_id,
                        owner_entity_id=case.proposer,
                        container_ref=args.get("container_ref") or f"genesis://{case.case_id}",
                        capabilities=["read_projection"],
                    )
                    entity_id = file_id
                elif case.kind == "contract":
                    entity_id = args.get("entity_id") or f"contract_{case.case_id}"
                else:
                    rec = self.hub.register_subject(
                        kind_map[case.kind],
                        case.display,
                        scopes=("participate",),
                        budget_units=0,
                        isolation=case.isolation,
                    )
                    entity_id = rec["entity_id"]
                out = self.phase5.register_genesis_identity(case_id, entity_id)
            elif step == "certify":
                if "verifier" not in args:
                    raise CongressError("GATE", "capability certifier must be chosen explicitly")
                out = self.phase5.certify_genesis_capability(case_id, args["verifier"])
            else:
                raise CongressError("STEP", step)
            self.persist()
            return out
        if op == "phase5_certamen_publish":
            domain_id = str(_require_present(args, "domain_id", "competition domain_id must be chosen explicitly"))
            if "budget_reserved" not in args:
                raise CongressError("GATE", "competition budget_reserved must be chosen explicitly")
            out = self.phase5.publish_competition(
                domain_id=domain_id,
                publisher=args.get("publisher") or self._require_operator(),
                requirement=args["requirement"],
                budget_reserved=int(args["budget_reserved"]),
                congress_id=args.get("congress_id") or self.selected_congress,
            )
            self.persist()
            return out
        if op == "phase5_evidence_digest":
            from .phase5 import _sha

            body = _require_present(args, "body", "proposal body must be entered explicitly")
            return {"sha256": _sha(body)}
        if op == "phase5_certamen_submit":
            body = args["body"]
            if "submitter" not in args:
                raise CongressError("GATE", "proposal submitter must be chosen explicitly")
            if "evidence_sha256" not in args or not str(args.get("evidence_sha256") or "").strip():
                raise CongressError("GATE", "evidence_sha256 must be supplied explicitly")
            competition = self.phase5.competitions[args["competition_id"]]
            domain_id = str(args.get("domain_id") or competition.domain_id)
            out = self.phase5.submit_proposal(
                args["competition_id"],
                submitter=args["submitter"],
                body=body,
                evidence_sha256=str(args["evidence_sha256"]),
                domain_id=domain_id,
                congress_id=args.get("congress_id"),
                delegated_members=list(args.get("delegated_members") or []) or None,
                shared_private=bool(args.get("shared_private", False)),
            )
            self.persist()
            return out
        if op == "phase5_certamen_advance":
            cid = args["competition_id"]
            step = args["step"]
            if step == "gates":
                out = self.phase5.run_safety_gates(
                    cid,
                    safety_ok=_require_explicit_bool(args, "safety_ok"),
                    regression_ok=_require_explicit_bool(args, "regression_ok"),
                )
            elif step == "score":
                if "score" not in args:
                    raise CongressError("GATE", "score must be entered explicitly")
                out = self.phase5.score_proposal(cid, args["proposal_id"], float(args["score"]))
            elif step == "select":
                out = self.phase5.select_proposal(cid, args.get("selector") or self._require_operator(), args["proposal_id"])
            elif step == "review":
                if "reviewer" not in args:
                    raise CongressError("GATE", "independent reviewer must be chosen explicitly")
                out = self.phase5.review_proposal(cid, args["reviewer"], args["proposal_id"], args.get("note") or "")
            elif step == "accept":
                if "verifier" not in args:
                    raise CongressError("GATE", "independent acceptor must be chosen explicitly")
                out = self.phase5.accept_qualified(
                    cid,
                    args["verifier"],
                    list(args.get("proposal_ids") or []),
                    fuse=_require_explicit_bool(args, "fuse"),
                )
            else:
                raise CongressError("STEP", step)
            self.persist()
            return out
        if op == "issue_passport":
            return self.passports.issue(args.get("entity_id") or self._require_operator(), audience=args.get("audience") or "local")
        if op == "verify_passport":
            return self.passports.verify(args["passport_id"], audience=args.get("audience"))
        if op == "revoke_passport":
            return self.passports.revoke(args["passport_id"])
        if op == "media_track_publish":
            owner = args.get("owner") or self._require_operator()
            principal = self.hub.ids.principals.get(owner)
            if principal and principal.isolation == "aurum_vita":
                raise CongressError("AURUM", "AURUM VITA subjects cannot publish media tracks")
            return self.media_tracks.publish(
                meeting_id=args.get("meeting_id") or self.selected_congress or "local",
                owner=owner,
                kind=args["kind"],
                label=args.get("label") or "",
            )
        if op == "media_track_state":
            return self.media_tracks.set_state(args["track_id"], args["state"])
        if op == "media_track_sync":
            return self.media_tracks.sync_event(args)
        if op == "native_vid_challenge":
            return self.native_vid.challenge(args.get("entity_id") or self._require_operator())
        if op == "native_vid_attest":
            return self.native_vid.attest(args["entity_id"], args["challenge"], args["signature_b64"])
        if op == "native_vid_verify":
            return self.native_vid.verify(args["token"])
        if op == "native_vid_revoke":
            return self.native_vid.revoke(args["token"])
        if op == "bridge_peer_dispatch":
            url = (args.get("url") or "").strip()
            if not url:
                raise CongressError("PEER", "peer url required")
            client = PeerClient(
                url,
                peer_id=args.get("source") or self._require_operator(),
                secret=args.get("secret") or "",
                isolation=args.get("source_isolation") or "",
            )
            return client.dispatch(
                source=args.get("source") or self._require_operator(),
                target=args.get("target") or "peer",
                action=args.get("action") or "echo",
                payload=dict(args.get("payload") or {}),
                rights_ok=bool(args.get("rights_ok")) if "rights_ok" in args else False,
                source_isolation=args.get("source_isolation") or "",
                target_isolation=args.get("target_isolation") or "",
            )
        if op == "bridge_loopback_dispatch":
            source = args.get("source") or self._require_operator()
            target = args["target"]
            src = self.hub.ids.principals.get(source)
            tgt = self.hub.ids.principals.get(target)
            if target not in self.loopback.peers:
                self.loopback.register_peer(target, isolation=(tgt.isolation if tgt else ""))
            return self.loopback.dispatch(
                source=source,
                target=target,
                action=args.get("action") or "echo",
                payload=dict(args.get("payload") or {}),
                rights_ok=bool(args.get("rights_ok")) if "rights_ok" in args else False,
                source_isolation=(src.isolation if src else ""),
                target_isolation=(tgt.isolation if tgt else ""),
            )
        if op == "phase6_record_decision":
            out = self.phase6.record_decision(
                congress_id=args.get("congress_id") or self.selected_congress or "",
                body=_require_present(args, "body", "decision body must be entered explicitly"),
                decision_id=args.get("decision_id") or "",
            )
            self.persist()
            return out
        if op == "phase6_submit_perspective":
            out = self.phase6.submit_perspective(
                congress_id=args.get("congress_id") or self.selected_congress or "",
                subject=args.get("subject") or self._require_operator(),
                stance=_require_present(args, "stance", "stance must be entered explicitly"),
                evidence=_require_present(args, "evidence", "evidence must be entered explicitly"),
                dissent=_require_explicit_bool(args, "dissent"),
                target=args.get("target") or "",
                rights_ok=_require_explicit_bool(args, "rights_ok"),
            )
            self.persist()
            return out
        if op == "phase6_open_review":
            out = self.phase6.open_review(
                decision_id=args["decision_id"],
                opener=args.get("opener") or self._require_operator(),
                rights_ok=_require_explicit_bool(args, "rights_ok"),
            )
            self.persist()
            return out
        if op == "phase6_attach_evidence":
            out = self.phase6.attach_counter_evidence(
                review_id=args["review_id"],
                subject=args.get("subject") or self._require_operator(),
                body=_require_present(args, "body", "counter-evidence must be entered explicitly"),
                dissent=_require_explicit_bool(args, "dissent"),
                rights_ok=_require_explicit_bool(args, "rights_ok"),
            )
            self.persist()
            return out
        if op == "phase6_close_review":
            if "outcome" not in args:
                raise CongressError("GATE", "outcome must be chosen explicitly")
            out = self.phase6.close_review(
                review_id=args["review_id"],
                closer=args.get("closer") or self._require_operator(),
                outcome=args["outcome"],
                rights_ok=_require_explicit_bool(args, "rights_ok"),
                quorum_ok=_require_explicit_bool(args, "quorum_ok"),
                audit_ok=_require_explicit_bool(args, "audit_ok"),
                amendment=args.get("amendment") or "",
            )
            self.persist()
            return out
        if op == "phase6_create_artifact":
            out = self.phase6.create_artifact(
                owner=args.get("owner") or self._require_operator(),
                congress_id=args.get("congress_id") or self.selected_congress or "",
                body=_require_present(args, "body", "artifact body must be entered explicitly"),
                scope=list(_require_present(args, "scope", "scope must be chosen explicitly")),
                rights_ok=_require_explicit_bool(args, "rights_ok"),
            )
            self.persist()
            return out
        if op == "phase6_grant_share":
            out = self.phase6.grant_share(
                owner=args.get("owner") or self._require_operator(),
                recipient=args["recipient"],
                artifact_id=args["artifact_id"],
                scope=list(_require_present(args, "scope", "scope must be chosen explicitly")),
                owner_grant=_require_explicit_bool(args, "owner_grant"),
            )
            self.persist()
            return out
        if op == "phase6_verify_review":
            return self.phase6.verify_review_chain(args["review_id"])
        if op == "phase_acceptance":
            return run_phase_acceptance(self.root, include_mac=bool(args.get("include_mac")))
        if op == "phase6_read_share":
            return self.phase6.read_share(reader=args.get("reader") or self._require_operator(), grant_id=args["grant_id"])
        if op == "phase6_revoke_share":
            out = self.phase6.revoke_share(
                owner=args.get("owner") or self._require_operator(),
                grant_id=args["grant_id"],
                owner_grant=_require_explicit_bool(args, "owner_grant"),
            )
            self.persist()
            return out
        if op == "opera_meet_handoff":
            subject = args.get("subject_id") or self._require_operator()
            principal = self.hub.ids.principals.get(subject)
            grants = args.get("grants")
            if not isinstance(grants, dict):
                raise CongressError("GATE", "meeting grants must be chosen explicitly")
            if "vita_auto" not in args:
                raise CongressError("GATE", "vita_auto must be entered explicitly")
            if "relation_state" not in args:
                raise CongressError("GATE", "relation_state must be entered explicitly")
            out = self.opera.handoff(
                invite_id=str(_require_present(args, "invite_id", "invite_id must be entered explicitly")),
                topic=str(_require_present(args, "topic", "topic must be entered explicitly")),
                relation_state=str(args.get("relation_state")),
                vita_auto=int(args.get("vita_auto")),
                grants={k: bool(v) for k, v in grants.items()},
                subject_id=subject,
                isolation=str(getattr(principal, "isolation", "") or args.get("isolation") or ""),
                display=args.get("display") or (principal.display if principal else "Opera guest"),
            )
            self.persist()
            return out
        if op == "opera_meet_leave":
            out = self.opera.leave(str(_require_present(args, "invite_id", "invite_id required")))
            self.persist()
            return out
        if op == "opera_meet_status":
            return self.opera.status()
        if op == "opera_meet_use":
            return self.opera.use(args["invite_id"], args["grant"], args["temp_auth"])
        if op == "mac_service_status":
            return mac_service_status(self.root)
        if op == "mac_service_start":
            name = args.get("name") or ""
            repo = Path(__file__).resolve().parents[1]
            if name == "meeting":
                return start_meeting(repo)
            if name == "vid":
                return start_vid(self.root)
            if name == "bridge":
                return start_bridge(self.root, args.get("node_id") or "node-a", int(args.get("port") or 7792))
            raise CongressError("GATE", "service name must be meeting, vid, or bridge")
        if op == "media_live_verify":
            return self._verify_media_live()
        if op == "vid_local_verify":
            return self._verify_local_vid()
        if op == "bridge_local_verify":
            return self._verify_local_bridge()
        raise CongressError("UNKNOWN_OP", op)

    def _verify_media_live(self) -> dict[str, Any]:
        import subprocess

        venv = Path.home() / "Library/Application Support/ClassroomLens/MeetingService/venv/bin/python"
        python = str(venv) if venv.is_file() else sys.executable
        proc = subprocess.run(
            [python, "-B", "-c", "from pathlib import Path; from UniversalCongress.media_live import verify_live_multitrack; import json; print(json.dumps(verify_live_multitrack(Path('.').resolve(), Path(%r))))" % str(self.root)],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            env={
                **{k: v for k, v in __import__("os").environ.items() if k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}},
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                "PYTHONDONTWRITEBYTECODE": "1",
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
            },
        )
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout)[-800:]}
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def _verify_local_vid(self) -> dict[str, Any]:
        started = start_vid(self.root)
        if not started.get("ok"):
            return started
        self.native_vid.endpoint = "http://127.0.0.1:7791"
        identity = __import__("UniversalCongress.vid_service", fromlist=["ensure_identity"]).ensure_identity(self.root / "vid-client")
        challenge = self.native_vid.challenge("mac-local")
        signature = __import__("UniversalCongress.vid_service", fromlist=["sign_challenge"]).sign_challenge(
            identity["private_path"], "mac-local", challenge["challenge"]
        )
        attested = self.native_vid._request(
            "POST",
            "/v1/attest",
            {
                "entity_id": "mac-local",
                "challenge": challenge["challenge"],
                "signature_b64": signature,
                "public_pem": identity["public_pem"],
            },
        )
        verified = self.native_vid.verify(attested["token"])
        evidence = {
            "ok": bool(verified.get("ok")),
            "storage": attested.get("storage"),
            "endpoint": "http://127.0.0.1:7791",
            "native_vid": True,
        }
        (self.root / "vid_live.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        (self.root / "native_vid.json").write_text(json.dumps({"endpoint": "http://127.0.0.1:7791", "local": True}), encoding="utf-8")
        return evidence

    def _verify_local_bridge(self) -> dict[str, Any]:
        from .bridge_node import BridgeRuntime, pair_with, send_event

        a = start_bridge(self.root, "node-a", 7792)
        b = start_bridge(self.root, "node-b", 7793)
        if not a.get("ok") or not b.get("ok"):
            return {"ok": False, "a": a, "b": b}
        local = BridgeRuntime(self.root / "bridge-client", "node-client")
        paired = pair_with(local, "http://127.0.0.1:7793")
        sent = send_event(local, "http://127.0.0.1:7793", "cognition", {"note": "mac-local-bridge"})
        evidence = {"ok": bool(paired.get("ok")) and bool(sent.get("ok")), "paired": paired, "event": sent, "mode": "local-two-process"}
        (self.root / "bridge_live.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        return evidence

    def _phase5_snapshot(self) -> dict[str, Any]:
        snap = self.phase5.snapshot()
        composites = {}
        for cid, row in (snap.get("composites") or {}).items():
            enriched = dict(row)
            try:
                enriched["separation_blockers"] = self.phase5.separation_blockers(cid)
            except CongressError:
                enriched["separation_blockers"] = []
            composites[cid] = enriched
        successions = {}
        for sid, row in (snap.get("successions") or {}).items():
            enriched = dict(row)
            enriched["blockers"] = self.phase5.succession_blockers(sid)
            successions[sid] = enriched
        geneses = {}
        for gid, row in (snap.get("geneses") or {}).items():
            enriched = dict(row)
            enriched["blockers"] = self.phase5.genesis_blockers(gid)
            enriched["non_inheritance"] = {
                "membership": False,
                "keys": False,
                "memory": False,
                "permissions": False,
                "balance": False,
                "credit": False,
            }
            geneses[gid] = enriched
        snap["composites"] = composites
        snap["successions"] = successions
        snap["geneses"] = geneses
        snap["phase5_status"] = accepted_status(self.root, "phase5")
        return snap

    def _phase6_snapshot(self) -> dict[str, Any]:
        snap = self.phase6.snapshot()
        snap["phase6_status"] = accepted_status(self.root, "phase6")
        return snap


def _error_payload(exc: Exception) -> dict[str, Any]:
    code = getattr(exc, "code", type(exc).__name__)
    message = getattr(exc, "message", str(exc))
    return {"ok": False, "error": {"code": code, "message": message}}


def serve(root: Optional[Path] = None) -> None:
    host = NativeCongressHost(root)
    sys.stdout.write(json.dumps({"ok": True, "event": "ready", "protocol": HOST_PROTOCOL, "flags": host.flags()}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req_id = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            op = req.get("op") or ""
            args = req.get("args") or {}
            result = host.handle(op, args)
            payload = {"id": req_id, "ok": True, "result": _jsonable(result)}
            if op != "snapshot":
                payload["snapshot"] = _jsonable(host.snapshot())
        except Exception as exc:  # noqa: BLE001 — host must stay up and report honestly
            payload = {"id": req_id, **_error_payload(exc)}
            if os.environ.get("VLENS_HOST_TRACE") == "1":
                payload["error"]["trace"] = traceback.format_exc()
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    serve(root)


if __name__ == "__main__":
    main()
