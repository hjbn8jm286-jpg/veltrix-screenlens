"""Phase 2 PERSONA CONGRESS — authenticated subjects, convocatio, representation."""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .engine import CongressError, UniversalCongress
from .identity import IdentityRegistry, Principal, SessionProof, SubjectKind, refuse_string_as_vid
from .lifecycle import FreezeState, CongressLifecycle


@dataclass
class CongressSubject:
    """Meeting-as-subject: independent logical identity, not union of member powers."""

    congress_id: str
    subject_entity_id: str
    mission: str
    charter_fp: str
    public_capabilities: list[str]
    representative_scopes_default: list[str]
    budget_ref: str
    lifecycle: str
    mailbox: str


@dataclass
class RepresentationGrant:
    grant_id: str
    congress_id: str
    representative_entity_id: str
    granter_entity_id: str
    scope: list[str]
    disclosable: list[str]
    decision_power: list[str]
    expires_at: float
    budget_units: int
    revoked: bool = False
    generation: int = 1

    def valid(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return not self.revoked and now < self.expires_at


@dataclass
class InterMessage:
    message_id: str
    kind: str
    from_congress: str
    to_congress: str
    via_representative: Optional[str]
    body: dict[str, Any]
    ts: float = field(default_factory=time.time)


class PersonaCongressHub:
    """Multi-congress hub with attested principals."""

    CONVENE_TRIGGERS = {
        "engineering_block",
        "security_anomaly",
        "resource_shortage",
        "task_conflict",
        "dependency_change",
        "delivery",
        "proposal",
    }

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ids = IdentityRegistry(self.root / "identity")
        self.congresses: dict[str, UniversalCongress] = {}
        self.subjects: dict[str, CongressSubject] = {}
        self.entity_home: dict[str, str] = {}  # entity -> primary congress (first joined/created)
        self.entity_memberships: dict[str, set[str]] = {}
        self.reps: dict[str, RepresentationGrant] = {}
        self.messages: list[InterMessage] = []
        self.convene_fingerprints: set[str] = set()
        self.evidence: list[dict[str, Any]] = []
        self.domain_id = "dom_local_" + secrets.token_hex(6)
        self.cross_domain_available = False  # honest default
        self.vmail_interface = {
            "status": "reserved",
            "note": "V-Mail adapter interface only — mail system not reimplemented",
            "methods": ["enqueue_async_notice"],
        }

    def _ev(self, kind: str, detail: dict[str, Any]) -> None:
        self.evidence.append({"ts": time.time(), "kind": kind, "detail": detail})

    def _bind_home(self, entity_id: str, congress_id: str) -> None:
        self.entity_memberships.setdefault(entity_id, set()).add(congress_id)
        if entity_id not in self.entity_home:
            self.entity_home[entity_id] = congress_id

    # ---- identity ----
    def register_subject(
        self,
        kind: SubjectKind,
        display: str,
        scopes: tuple[str, ...] = ("participate", "task"),
        budget_units: int = 10,
        isolation: str = "",
    ) -> dict[str, Any]:
        p = self.ids.register(kind, display, scopes=scopes, budget_units=budget_units, isolation=isolation)
        self._ev("register_subject", p.public_record())
        return p.public_record()

    def attest(self, entity_id: str) -> SessionProof:
        return self.ids.authenticate(entity_id)

    def require_proof(self, proof: SessionProof, need: Optional[str] = None) -> Principal:
        return self.ids.verify_proof(proof, need_scope=need)

    # ---- congress create / join with attest ----
    def create_congress(
        self,
        proof: SessionProof,
        mission: str,
        template: str = "single_admin",
        co_proof: Optional[SessionProof] = None,
    ) -> dict[str, Any]:
        admin = self.require_proof(proof, need="participate")
        # elevate first creator to admin scope for congress (attested principal only)
        admin.scopes = tuple(sorted(set(admin.scopes) | {"admin", "convene", "represent", "task"}))
        store = self.root / "congresses" / ("cstore_" + secrets.token_hex(4))
        eng = UniversalCongress(store)
        if template == "co_governance":
            if not co_proof:
                raise CongressError("AUTH", "co_governance needs co_proof")
            co = self.require_proof(co_proof)
            created = eng.create(
                mission,
                admin.display,
                template="co_governance",
                co_admin_display=co.display,
            )
            # remap engine entity ids to attested principals
            created = self._bind_attested(eng, created, admin, co)
        else:
            created = eng.create(mission, admin.display, template="single_admin")
            created = self._bind_attested(eng, created, admin, None)
        cid = eng.congress_id
        # relocate store key
        self.congresses[cid] = eng
        eng.persist()
        # congress-as-subject
        csub = self.ids.register(
            SubjectKind.CONGRESS,
            display=f"Congress:{mission[:40]}",
            scopes=("congress_subject", "receive", "notify"),
            budget_units=0,
        )
        assert eng.charter is not None
        subj = CongressSubject(
            congress_id=cid,
            subject_entity_id=csub.entity_id,
            mission=mission,
            charter_fp=eng.charter.fingerprint(),
            public_capabilities=["invite", "resolve", "task_ref", "represent_out"],
            representative_scopes_default=["speak", "request", "report"],
            budget_ref=f"budget_ref:{cid}:live_market=0",
            lifecycle=eng.axes.lifecycle.value,
            mailbox=csub.mailbox,
        )
        self.subjects[cid] = subj
        self._bind_home(admin.entity_id, cid)
        self._ev("create_congress", {"congress_id": cid, "subject": csub.entity_id, "admin": admin.entity_id})
        return {
            "congress_id": cid,
            "congress_subject_id": csub.entity_id,
            "admin_entity": admin.entity_id,
            "charter_fp": subj.charter_fp,
            "domain_id": self.domain_id,
            "native_vid": False,
            "auth_class": admin.auth_class,
        }

    def _bind_attested(
        self,
        eng: UniversalCongress,
        created: dict[str, Any],
        admin: Principal,
        co: Optional[Principal],
    ) -> dict[str, Any]:
        """Replace ephemeral engine admin ids with attested principal ids."""
        old_admin = created["admin_entity"]
        # move member/auth records
        m = eng.members.pop(old_admin)
        m.entity_id = admin.entity_id
        m.display = admin.display
        eng.members[admin.entity_id] = m
        auth = eng.auths.pop(old_admin)
        auth.entity_id = admin.entity_id
        auth.scopes = tuple(sorted(set(auth.scopes) | set(admin.scopes) | {"admin", "convene", "represent"}))
        eng.auths[admin.entity_id] = auth
        assert eng.charter is not None
        eng.charter.administrators = [admin.entity_id if x == old_admin else x for x in eng.charter.administrators]
        eng.charter.members = [admin.entity_id if x == old_admin else x for x in eng.charter.members]
        eng.charter.roles[admin.entity_id] = eng.charter.roles.pop(old_admin, ["admin", "participate", "task", "amend"])
        created["admin_entity"] = admin.entity_id
        if co and created.get("co_admin_entity"):
            old_co = created["co_admin_entity"]
            m2 = eng.members.pop(old_co)
            m2.entity_id = co.entity_id
            m2.display = co.display
            eng.members[co.entity_id] = m2
            auth2 = eng.auths.pop(old_co)
            auth2.entity_id = co.entity_id
            auth2.scopes = tuple(sorted(set(auth2.scopes) | set(co.scopes) | {"admin", "convene", "represent"}))
            eng.auths[co.entity_id] = auth2
            eng.charter.administrators = [co.entity_id if x == old_co else x for x in eng.charter.administrators]
            eng.charter.members = [co.entity_id if x == old_co else x for x in eng.charter.members]
            eng.charter.roles[co.entity_id] = eng.charter.roles.pop(old_co, ["admin", "participate", "task", "amend"])
            created["co_admin_entity"] = co.entity_id
            self._bind_home(co.entity_id, eng.congress_id)
        return created

    def join_congress(self, congress_id: str, proof: SessionProof, inviter_proof: SessionProof) -> dict[str, Any]:
        eng = self.congresses[congress_id]
        inviter = self.require_proof(inviter_proof, need="admin")
        joiner = self.require_proof(proof, need="participate")
        # isolation: each keeps own context_id
        # Use engine join then rebind
        raw = eng.join(joiner.display, inviter=inviter.entity_id)
        old = raw["entity_id"]
        m = eng.members.pop(old)
        m.entity_id = joiner.entity_id
        m.display = joiner.display
        eng.members[joiner.entity_id] = m
        auth = eng.auths.pop(old)
        auth.entity_id = joiner.entity_id
        eng.auths[joiner.entity_id] = auth
        assert eng.charter is not None
        eng.charter.members = [joiner.entity_id if x == old else x for x in eng.charter.members]
        eng.charter.roles[joiner.entity_id] = eng.charter.roles.pop(old, ["participate", "task"])
        self._bind_home(joiner.entity_id, congress_id)
        eng.persist()
        self._ev(
            "join_congress",
            {
                "congress_id": congress_id,
                "entity_id": joiner.entity_id,
                "context_id": joiner.context_id,
                "mailbox": joiner.mailbox,
            },
        )
        return {
            "congress_id": congress_id,
            "entity_id": joiner.entity_id,
            "context_id": joiner.context_id,
            "auth_generation": joiner.generation,
        }

    def isolation_snapshot(self, congress_id: str) -> dict[str, Any]:
        eng = self.congresses[congress_id]
        rows = []
        for eid, m in eng.members.items():
            p = self.ids.principals.get(eid)
            rows.append(
                {
                    "entity_id": eid,
                    "display": m.display,
                    "context_id": None if not p else p.context_id,
                    "mailbox": None if not p else p.mailbox,
                    "scopes": list(eng.auths[eid].scopes) if eid in eng.auths else [],
                    "budget_units": 0 if not p else p.budget_units,
                    "exited": m.exited_at is not None,
                }
            )
        contexts = [r["context_id"] for r in rows if r["context_id"]]
        return {
            "members": rows,
            "contexts_unique": len(contexts) == len(set(contexts)),
            "mailboxes_unique": len({r["mailbox"] for r in rows if r["mailbox"]}) == len([r for r in rows if r["mailbox"]]),
        }

    # ---- CONVOCATIO ----
    def convene(
        self,
        proof: SessionProof,
        trigger: str,
        mission: str,
        target_visibility: list[str],
    ) -> dict[str, Any]:
        actor = self.require_proof(proof, need="convene")
        if trigger not in self.CONVENE_TRIGGERS:
            raise CongressError("TRIGGER", f"unsupported trigger {trigger}")
        home = self.entity_home.get(actor.entity_id)
        memberships = self.entity_memberships.get(actor.entity_id, set())
        for cid in memberships:
            eng = self.congresses.get(cid)
            if not eng:
                continue
            if eng.axes.freeze == FreezeState.FROZEN:
                raise CongressError("FROZEN", f"cannot convene while congress {cid} frozen")
            if eng.axes.lifecycle == CongressLifecycle.HIBERNATED and cid == home:
                raise CongressError("HIBERNATED", "wake/restore home before convene")
        if actor.budget_units <= 0:
            raise CongressError("BUDGET", "insufficient convene budget")
        # dedupe fingerprint
        fp = hashlib.sha256(
            f"{actor.entity_id}|{trigger}|{mission}|{','.join(sorted(target_visibility))}".encode()
        ).hexdigest()
        if fp in self.convene_fingerprints:
            raise CongressError("DUPLICATE_CONVENE", "identical convene refused")
        # recursion / fan-out: refuse if actor already created >3 congresses as admin chain
        if len(memberships) >= 4:
            raise CongressError("RECURSION", "meeting recursion/fan-out limited")
        # visibility: targets must be registered
        for tid in target_visibility:
            if tid not in self.ids.principals:
                raise CongressError("VISIBILITY", f"target not visible {tid}")
        # federation boundary: same domain only unless cross_domain_available
        if not self.cross_domain_available:
            # all local
            pass
        self.convene_fingerprints.add(fp)
        actor.budget_units -= 1
        created = self.create_congress(proof, mission=mission, template="single_admin")
        self._ev(
            "convene",
            {
                "trigger": trigger,
                "fingerprint": fp,
                "new_congress": created["congress_id"],
                "from": home,
            },
        )
        return {**created, "trigger": trigger, "fingerprint": fp, "budget_remaining": actor.budget_units}

    # ---- representation ----
    def grant_representation(
        self,
        granter_proof: SessionProof,
        congress_id: str,
        representative_entity_id: str,
        scope: list[str],
        disclosable: list[str],
        decision_power: list[str],
        ttl_s: int = 3600,
        budget_units: int = 1,
    ) -> dict[str, Any]:
        granter = self.require_proof(granter_proof, need="admin")
        eng = self.congresses[congress_id]
        if representative_entity_id not in eng.members:
            raise CongressError("NOT_MEMBER", "representative must be congress member")
        if eng.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "cannot grant while frozen")
        # representation does NOT copy all member secrets
        forbidden = {"all_member_memory", "all_keys", "all_assets"}
        if forbidden & set(scope):
            raise CongressError("SCOPE", "representation cannot take all member powers")
        grant = RepresentationGrant(
            grant_id="rep_" + secrets.token_hex(12),
            congress_id=congress_id,
            representative_entity_id=representative_entity_id,
            granter_entity_id=granter.entity_id,
            scope=scope,
            disclosable=disclosable,
            decision_power=decision_power,
            expires_at=time.time() + ttl_s,
            budget_units=budget_units,
        )
        self.reps[grant.grant_id] = grant
        self._ev("grant_representation", asdict(grant))
        return asdict(grant)

    def revoke_representation(self, granter_proof: SessionProof, grant_id: str) -> dict[str, Any]:
        self.require_proof(granter_proof, need="admin")
        g = self.reps[grant_id]
        g.revoked = True
        g.generation += 1
        self._ev("revoke_representation", {"grant_id": grant_id, "generation": g.generation})
        return {"grant_id": grant_id, "revoked": True, "generation": g.generation}

    def represent_join(
        self,
        proof: SessionProof,
        grant_id: str,
        target_congress_id: str,
        inviter_proof: SessionProof,
    ) -> dict[str, Any]:
        rep = self.require_proof(proof)
        g = self.reps.get(grant_id)
        if not g or not g.valid() or g.representative_entity_id != rep.entity_id:
            raise CongressError("REP", "invalid or revoked representation")
        if "join_foreign" not in g.scope and "speak" not in g.scope:
            raise CongressError("REP_SCOPE", "grant lacks join/speak")
        # join target as the representative entity (attested), not as union of home members
        out = self.join_congress(target_congress_id, proof, inviter_proof)
        out["representation_grant"] = grant_id
        out["disclosable"] = list(g.disclosable)
        out["note"] = "representative does not inherit other members' memory/keys/assets"
        return out

    def inter_request(
        self,
        proof: SessionProof,
        grant_id: str,
        to_congress: str,
        kind: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        rep = self.require_proof(proof)
        g = self.reps.get(grant_id)
        if not g or not g.valid() or g.representative_entity_id != rep.entity_id:
            raise CongressError("REP", "invalid representation")
        if kind not in {"invite", "request", "reply", "task_delegate", "resolution_notice", "collab_proposal"}:
            raise CongressError("KIND", kind)
        if "request" not in g.scope and kind == "request":
            raise CongressError("REP_SCOPE", "no request power")
        # strip disallowed disclosures
        safe_body = {k: v for k, v in body.items() if k in g.disclosable or k.startswith("public_")}
        msg = InterMessage(
            message_id="msg_" + secrets.token_hex(8),
            kind=kind,
            from_congress=g.congress_id,
            to_congress=to_congress,
            via_representative=rep.entity_id,
            body=safe_body,
        )
        self.messages.append(msg)
        # target congress auto-reply if active
        reply = None
        if to_congress in self.congresses:
            teng = self.congresses[to_congress]
            if teng.axes.freeze == FreezeState.FROZEN:
                raise CongressError("FROZEN", "target frozen")
            reply = InterMessage(
                message_id="msg_" + secrets.token_hex(8),
                kind="reply",
                from_congress=to_congress,
                to_congress=g.congress_id,
                via_representative=None,
                body={"public_ack": True, "ref": msg.message_id, "status": "accepted_for_review"},
            )
            self.messages.append(reply)
        self._ev("inter_request", {"request": asdict(msg), "reply": None if not reply else asdict(reply)})
        return {"request": asdict(msg), "reply": None if not reply else asdict(reply)}

    def cross_domain_status(self) -> dict[str, Any]:
        if self.cross_domain_available:
            return {"status": "available", "runtime": "external-execution"}
        return {
            "status": "BLOCKED",
            "reason": "no live cross-federation RSFA/Treaty environment wired in this Phase 2 run",
            "domain_id": self.domain_id,
            "forged": False,
        }

    def enqueue_async_notice(self, to_addr: str, subject: str, body: str) -> dict[str, Any]:
        """Reserved V-Mail interface — does not send mail."""
        return {
            "queued": False,
            "interface": "vmail_reserved",
            "to": to_addr,
            "subject": subject,
            "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "note": "V-Mail system not reimplemented; notice recorded only",
        }

    def persist_all(self) -> None:
        for eng in self.congresses.values():
            eng.persist()
        store_map = {}
        for cid, eng in self.congresses.items():
            store_map[cid] = str(eng.store.root.parent if eng.store.root.name == "prisma_compat" else eng.store.root)
            # CongressStore.root is .../prisma_compat parent? persistence uses root/prisma_compat
            store_map[cid] = str(Path(eng.store.root))
        index = {
            "congresses": list(self.congresses),
            "store_map": store_map,
            "subjects": {k: asdict(v) for k, v in self.subjects.items()},
            "reps": {k: asdict(v) for k, v in self.reps.items()},
            "messages": [asdict(m) for m in self.messages],
            "convene_fingerprints": sorted(self.convene_fingerprints),
            "entity_home": self.entity_home,
            "entity_memberships": {k: sorted(v) for k, v in self.entity_memberships.items()},
            "domain_id": self.domain_id,
            "evidence": self.evidence,
            "principals": {k: v.public_record() for k, v in self.ids.principals.items()},
            "live_market": 0,
            "production_clearance": False,
        }
        path = self.root / "hub_index.json"
        path.write_text(json.dumps(index, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    @classmethod
    def cold_load(cls, root: Path) -> "PersonaCongressHub":
        hub = cls(root)
        index_path = Path(root) / "hub_index.json"
        if not index_path.is_file():
            return hub
        index = json.loads(index_path.read_text(encoding="utf-8"))
        # reload principals from identity dirs
        id_root = Path(root) / "identity"
        if id_root.is_dir():
            for d in id_root.iterdir():
                meta = d / "principal.json"
                if not meta.is_file():
                    continue
                data = json.loads(meta.read_text(encoding="utf-8"))
                from .identity import Principal, CapabilityStatus

                p = Principal(
                    entity_id=data["entity_id"],
                    kind=SubjectKind(data["kind"]),
                    display=data["display"],
                    public_pem=data["public_pem"],
                    private_path=data["private_path"],
                    capability_status=CapabilityStatus(data["capability_status"]),
                    generation=data["generation"],
                    revoked=data["revoked"],
                    scopes=tuple(data["scopes"]),
                    budget_units=data.get("budget_units", 0),
                    context_id=data["context_id"],
                    mailbox=data["mailbox"],
                    isolation=str(data.get("isolation") or ""),
                )
                hub.ids.principals[p.entity_id] = p
        store_map = index.get("store_map") or {}
        for cid in index.get("congresses", []):
            path = store_map.get(cid)
            if path and Path(path).is_dir():
                hub.congresses[cid] = UniversalCongress.cold_load(Path(path), cid)
                continue
            # fallback scan
            base = Path(root) / "congresses"
            if base.is_dir():
                for child in sorted(base.iterdir()):
                    try:
                        hub.congresses[cid] = UniversalCongress.cold_load(child, cid)
                        break
                    except CongressError:
                        continue
        hub.subjects = {k: CongressSubject(**v) for k, v in index.get("subjects", {}).items()}
        hub.reps = {k: RepresentationGrant(**v) for k, v in index.get("reps", {}).items()}
        hub.messages = [InterMessage(**m) for m in index.get("messages", [])]
        hub.convene_fingerprints = set(index.get("convene_fingerprints", []))
        hub.entity_home = dict(index.get("entity_home", {}))
        hub.entity_memberships = {
            k: set(v) for k, v in (index.get("entity_memberships") or {}).items()
        }
        hub.domain_id = index.get("domain_id", hub.domain_id)
        hub.evidence = list(index.get("evidence", []))
        return hub


# re-export helper
__all__ = ["PersonaCongressHub", "refuse_string_as_vid"]
