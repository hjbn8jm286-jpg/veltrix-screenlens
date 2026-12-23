"""Phase 6 local candidate tests: plural cognition, review, and shared cognition."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from UniversalCongress.engine import CongressError
from UniversalCongress.identity import IdentityRegistry, SubjectKind
from UniversalCongress.native_host import NativeCongressHost
from UniversalCongress.phase6 import Phase6Engine


class TestPhase6(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ids = IdentityRegistry(self.root / "id")
        self.human = self.ids.register(SubjectKind.HUMAN, "Human")
        self.agent = self.ids.register(SubjectKind.AGENT, "Agent")
        self.other = self.ids.register(SubjectKind.AGENT, "Other")
        self.marked = self.ids.register(SubjectKind.AGENT, "ordinary-marked", isolation="aurum_vita")
        self.frozen = {"cng_frozen": True}
        self.engine = Phase6Engine(
            self.root / "p6",
            principals=self.ids.principals,
            congress_freeze=lambda cid: self.frozen.get(cid, False),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_plural_perspectives_keep_dissent(self) -> None:
        first = self.engine.submit_perspective(
            congress_id="cng_open",
            subject=self.human.entity_id,
            stance="support",
            evidence="minutes",
            dissent=False,
            target="resolution-1",
            rights_ok=True,
        )
        second = self.engine.submit_perspective(
            congress_id="cng_open",
            subject=self.agent.entity_id,
            stance="oppose",
            evidence="counter-note",
            dissent=True,
            target="resolution-1",
            rights_ok=True,
        )
        self.assertFalse(first["consensus_forced"])
        self.assertTrue(second["dissent"])
        snap = self.engine.snapshot()
        self.assertEqual(len(snap["perspectives"]), 2)
        self.assertFalse(snap["consensus_forced"])
        self.assertEqual(snap["phase6_status"], "candidate_local")

    def test_missing_rights_and_freeze_and_aurum(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_perspective(
                congress_id="cng_open",
                subject=self.human.entity_id,
                stance="support",
                evidence="minutes",
                dissent=False,
                target="r1",
                rights_ok=False,
            )
        self.assertEqual(ctx.exception.code, "RIGHTS")
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_perspective(
                congress_id="cng_frozen",
                subject=self.human.entity_id,
                stance="support",
                evidence="minutes",
                dissent=False,
                target="r1",
                rights_ok=True,
            )
        self.assertEqual(ctx.exception.code, "FROZEN")
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_perspective(
                congress_id="cng_open",
                subject=self.marked.entity_id,
                stance="support",
                evidence="minutes",
                dissent=False,
                target="r1",
                rights_ok=True,
            )
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_review_hash_link_does_not_overwrite(self) -> None:
        decision = self.engine.record_decision(congress_id="cng_open", body="adopt plan A")
        review = self.engine.open_review(decision_id=decision["decision_id"], opener=self.human.entity_id, rights_ok=True)
        self.engine.attach_counter_evidence(
            review_id=review["review_id"],
            subject=self.agent.entity_id,
            body="plan A misses cost",
            dissent=True,
            rights_ok=True,
        )
        with self.assertRaises(CongressError) as ctx:
            self.engine.close_review(
                review_id=review["review_id"],
                closer=self.human.entity_id,
                outcome="amended",
                rights_ok=True,
                quorum_ok=False,
                audit_ok=True,
                amendment="plan B",
            )
        self.assertEqual(ctx.exception.code, "GATE")
        closed = self.engine.close_review(
            review_id=review["review_id"],
            closer=self.human.entity_id,
            outcome="amended",
            rights_ok=True,
            quorum_ok=True,
            audit_ok=True,
            amendment="plan B",
        )
        self.assertTrue(closed["original_unchanged"])
        self.assertEqual(closed["original_body"], "adopt plan A")
        self.assertEqual(self.engine.decisions[decision["decision_id"]].body, "adopt plan A")
        self.assertTrue(closed["link_sha256"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.record_decision(congress_id="cng_open", body="overwrite", decision_id=decision["decision_id"])
        self.assertEqual(ctx.exception.code, "IMMUTABLE")

    def test_share_grant_revoke_and_secret_refusal(self) -> None:
        artifact = self.engine.create_artifact(
            owner=self.human.entity_id,
            congress_id="cng_open",
            body="shared analysis",
            scope=["read"],
            rights_ok=True,
        )
        with self.assertRaises(CongressError) as ctx:
            self.engine.grant_share(
                owner=self.human.entity_id,
                recipient=self.agent.entity_id,
                artifact_id=artifact["artifact_id"],
                scope=["read"],
                owner_grant=False,
            )
        self.assertEqual(ctx.exception.code, "RIGHTS")
        grant = self.engine.grant_share(
            owner=self.human.entity_id,
            recipient=self.agent.entity_id,
            artifact_id=artifact["artifact_id"],
            scope=["read"],
            owner_grant=True,
        )
        self.assertFalse(grant["private_key_copied"])
        read = self.engine.read_share(reader=self.agent.entity_id, grant_id=grant["grant_id"])
        self.assertEqual(read["body"], "shared analysis")
        with self.assertRaises(CongressError) as ctx:
            self.engine.read_share(reader=self.other.entity_id, grant_id=grant["grant_id"])
        self.assertEqual(ctx.exception.code, "RIGHTS")
        self.engine.revoke_share(owner=self.human.entity_id, grant_id=grant["grant_id"], owner_grant=True)
        with self.assertRaises(CongressError) as ctx:
            self.engine.read_share(reader=self.agent.entity_id, grant_id=grant["grant_id"])
        self.assertEqual(ctx.exception.code, "RIGHTS")
        with self.assertRaises(CongressError) as ctx:
            self.engine.create_artifact(
                owner=self.human.entity_id,
                congress_id="cng_open",
                body="contains private_key material",
                scope=["read"],
                rights_ok=True,
            )
        self.assertEqual(ctx.exception.code, "RIGHTS")
        with self.assertRaises(CongressError) as ctx:
            self.engine.grant_share(
                owner=self.human.entity_id,
                recipient=self.marked.entity_id,
                artifact_id=artifact["artifact_id"],
                scope=["read"],
                owner_grant=True,
            )
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_host_gates_and_flags(self) -> None:
        host = NativeCongressHost(self.root / "host")
        flags = host.flags()
        self.assertTrue(flags["phase6_started"])
        self.assertEqual(flags["phase6_status"], "candidate_local")
        self.assertFalse(flags["production_clearance"])
        self.assertEqual(flags["live_market"], 0)
        self.assertFalse(flags["native_vid"])
        self.assertEqual(flags["media_multi_track"], "PARTIAL")
        self.assertIn(flags["bridge_cross_system"], {"not_started", "unverified"})
        self.assertNotEqual(flags["bridge_cross_system"], "LOCAL_READY")
        human = host.handle("register_subject", {"kind": "human", "display": "Op", "isolation": ""})
        host.handle("set_operator", {"entity_id": human["entity_id"]})
        with self.assertRaises(CongressError) as ctx:
            host.handle(
                "phase6_submit_perspective",
                {
                    "subject": human["entity_id"],
                    "stance": "support",
                    "evidence": "note",
                    "dissent": False,
                    "target": "r1",
                },
            )
        self.assertEqual(ctx.exception.code, "GATE")
        submitted = host.handle(
            "phase6_submit_perspective",
            {
                "subject": human["entity_id"],
                "stance": "support",
                "evidence": "note",
                "dissent": True,
                "target": "r1",
                "rights_ok": True,
            },
        )
        self.assertTrue(submitted["dissent_retained"])
        snap = host.snapshot()
        self.assertEqual(snap["phase6"]["phase6_status"], "candidate_local")
        self.assertEqual(snap["unimplemented"][1]["status"], "candidate_local")


if __name__ == "__main__":
    unittest.main()
