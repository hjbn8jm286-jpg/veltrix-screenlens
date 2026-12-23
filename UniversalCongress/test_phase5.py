"""Phase 5 local candidate tests, including adversarial invariants."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from UniversalCongress.engine import CongressError
from UniversalCongress.identity import IdentityRegistry, SubjectKind
from UniversalCongress.phase5 import Phase5Engine


class TestPhase5(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ids = IdentityRegistry(self.root / "id")
        self.human = self.ids.register(SubjectKind.HUMAN, "Human", scopes=("participate", "admin"))
        self.agent_a = self.ids.register(SubjectKind.AGENT, "AgentA", scopes=("participate", "task"))
        self.agent_b = self.ids.register(SubjectKind.AGENT, "AgentB", scopes=("participate", "task"))
        self.agent_c = self.ids.register(SubjectKind.AGENT, "AgentC", scopes=("participate", "task"))
        self.frozen = {"cng_frozen": True}
        self.engine = Phase5Engine(
            self.root / "p5",
            principals=self.ids.principals,
            congress_freeze=lambda cid: self.frozen.get(cid, False),
            congress_members=lambda cid: {self.human.entity_id, self.agent_a.entity_id, self.agent_b.entity_id},
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _compose(self, **kw):
        args = dict(
            members=[self.agent_a.entity_id, self.agent_b.entity_id],
            kind="task",
            mission="joint review",
            representative=self.agent_a.entity_id,
            declared_capabilities=["review"],
            member_delegations={self.agent_a.entity_id: ["review"]},
            budget_reserved=5,
        )
        args.update(kw)
        return self.engine.compose(**args)

    def test_compose_preserves_member_identities(self) -> None:
        out = self._compose()
        self.assertEqual(set(out["members"]), {self.agent_a.entity_id, self.agent_b.entity_id})
        self.assertNotEqual(out["composite_id"], self.agent_a.entity_id)
        self.assertTrue(out["constitution"]["permission_union_forbidden"])

    def test_permission_union_rejected(self) -> None:
        out = self._compose(declared_capabilities=["review", "admin_all"], member_delegations={self.agent_a.entity_id: ["review"]})
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "admin_all", owner_grant=True)
        self.assertEqual(ctx.exception.code, "UNION")
        # declared but not delegated
        out2 = self._compose(declared_capabilities=["write"], member_delegations={self.agent_a.entity_id: ["review"]})
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out2["composite_id"], self.agent_a.entity_id, "write", owner_grant=True)
        self.assertEqual(ctx.exception.code, "UNION")

    def test_invoke_requires_owner_and_domain(self) -> None:
        out = self._compose()
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=False)
        self.assertEqual(ctx.exception.code, "OWNER")
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, domain_allows=False)
        self.assertEqual(ctx.exception.code, "GRANT")
        self.engine.grant_capability(self.agent_b.entity_id, self.agent_a.entity_id, "review")
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, domain_allows=False)
        self.assertEqual(ctx.exception.code, "DOMAIN")
        ok = self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, cost=1)
        self.assertFalse(ok["permission_union"])

    def test_duplicate_exec_and_budget(self) -> None:
        out = self._compose(budget_reserved=1)
        self.engine.grant_capability(self.agent_b.entity_id, self.agent_a.entity_id, "review")
        self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, cost=1)
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, cost=0)
        self.assertEqual(ctx.exception.code, "DUPLICATE_EXEC")
        out2 = self._compose(budget_reserved=0)
        self.engine.grant_capability(self.agent_b.entity_id, self.agent_a.entity_id, "review")
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out2["composite_id"], self.agent_a.entity_id, "review", owner_grant=True, cost=1)
        self.assertEqual(ctx.exception.code, "BUDGET")

    def test_recursion_and_cycle(self) -> None:
        parent = self._compose(kind="recursive")
        child = self._compose(kind="recursive", parent_composite_id=parent["composite_id"])
        grand = self._compose(kind="recursive", parent_composite_id=child["composite_id"])
        with self.assertRaises(CongressError) as ctx:
            self._compose(kind="recursive", parent_composite_id=grand["composite_id"])
        self.assertEqual(ctx.exception.code, "RECURSION")

    def test_separation_checks_and_no_revive(self) -> None:
        out = self._compose()
        cid = out["composite_id"]
        self.engine.add_composite_task(cid, "t1")
        with self.assertRaises(CongressError) as ctx:
            self.engine.separate_composite(cid, self.agent_a.entity_id, settle_budget=True)
        self.assertEqual(ctx.exception.code, "TASKS")
        self.engine.complete_composite_task(cid, "t1")
        self.engine.add_composite_obligation(cid, "deliver")
        with self.assertRaises(CongressError) as ctx:
            self.engine.separate_composite(cid, self.agent_a.entity_id, settle_budget=True)
        self.assertEqual(ctx.exception.code, "OBLIGATION")
        self.engine.composites[cid].obligations.clear()
        grant = self.engine.grant_capability(self.agent_a.entity_id, self.agent_b.entity_id, "review")
        self.engine.composites[cid].grants.append(grant["grant_id"])
        separated = self.engine.separate_composite(cid, self.agent_a.entity_id, settle_budget=True)
        self.assertTrue(separated["old_grants_revoked"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.revive_revoked_grant(grant["grant_id"])
        self.assertEqual(ctx.exception.code, "REVOKED")

    def test_freeze_blocks_compose(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self._compose(congress_id="cng_frozen")
        self.assertEqual(ctx.exception.code, "FROZEN")

    def test_aurum_blocked_in_compose(self) -> None:
        # fabricate an aurum-looking id that is also a principal
        aurum = self.ids.register(SubjectKind.AGENT, "aurum-bot", isolation="aurum_vita")
        with self.assertRaises(CongressError) as ctx:
            self._compose(members=[self.agent_a.entity_id, aurum.entity_id], representative=self.agent_a.entity_id)
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_aurum_ordinary_name_blocked_by_isolation_marker(self) -> None:
        marked = self.ids.register(SubjectKind.AGENT, "ordinary-peer", isolation="aurum_vita")
        self.assertEqual(marked.display, "ordinary-peer")
        self.assertEqual(marked.isolation, "aurum_vita")
        self.assertNotIn("aurum", marked.entity_id.lower())
        self.assertNotIn("vita", marked.entity_id.lower())
        with self.assertRaises(CongressError) as ctx:
            self._compose(members=[self.agent_a.entity_id, marked.entity_id], representative=self.agent_a.entity_id)
        self.assertEqual(ctx.exception.code, "AURUM")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_succession(
                mode="partial",
                sources=[marked.entity_id],
                targets=[self.agent_b.entity_id],
                items=["mission"],
                proposer=self.human.entity_id,
            )
        self.assertEqual(ctx.exception.code, "AURUM")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_live",
                proposer=marked.entity_id,
                kind="agent",
                display="child",
                relation="delegated",
                parent_delegation=["task"],
                budget_reserved=1,
            )
        self.assertEqual(ctx.exception.code, "AURUM")
        with self.assertRaises(CongressError) as ctx:
            self.engine.publish_competition(
                domain_id="dom_plain",
                publisher=marked.entity_id,
                requirement="need a note",
                budget_reserved=1,
            )
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_unmarked_ordinary_name_is_not_hard_isolated(self) -> None:
        unmarked = self.ids.register(SubjectKind.AGENT, "ordinary-unmarked")
        self.assertEqual(unmarked.isolation, "")
        composed = self._compose(members=[self.agent_a.entity_id, unmarked.entity_id], representative=self.agent_a.entity_id)
        self.assertIn(unmarked.entity_id, composed["members"])
        case = self.engine.propose_succession(
            mode="partial",
            sources=[unmarked.entity_id],
            targets=[self.agent_b.entity_id],
            items=["mission"],
            proposer=self.human.entity_id,
        )
        self.assertEqual(case["status"], "proposed")
        uncovered = self.engine.snapshot()["aurum_isolation"]["uncovered"]
        self.assertTrue(any("unmarked ordinary-named" in item for item in uncovered))

    def test_succession_happy_path_and_rollback(self) -> None:
        case = self.engine.propose_succession(
            mode="partial",
            sources=[self.agent_a.entity_id],
            targets=[self.agent_b.entity_id],
            items=["mission", "tasks"],
            proposer=self.human.entity_id,
        )
        self.engine.verify_succession_provenance(case["case_id"], rights_ok=True, conflict=False)
        self.engine.approve_succession(case["case_id"], self.human.entity_id)
        self.engine.accept_succession(case["case_id"], self.agent_a.entity_id)
        self.engine.accept_succession(case["case_id"], self.agent_b.entity_id)
        self.engine.isolate_handoff(case["case_id"], {"mission": "continue", "tasks": "t1"})
        with self.assertRaises(CongressError) as ctx:
            self.engine.verify_handoff(case["case_id"], self.agent_a.entity_id)
        self.assertEqual(ctx.exception.code, "SEPARATION")
        self.engine.verify_handoff(case["case_id"], self.agent_c.entity_id)
        self.engine.switch_succession(case["case_id"])
        done = self.engine.revoke_old_succession_grants(case["case_id"])
        self.assertEqual(done["status"], "completed")
        rolled = self.engine.rollback_succession(case["case_id"])
        self.assertEqual(rolled["status"], "rolled_back")

    def test_succession_never_copies_keys_or_balance(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_succession(
                mode="whole",
                sources=[self.agent_a.entity_id],
                targets=[self.agent_b.entity_id],
                items=["private_key", "balance"],
                proposer=self.human.entity_id,
            )
        self.assertEqual(ctx.exception.code, "FORBIDDEN_ITEM")

    def test_succession_human_impersonation_blocked(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_succession(
                mode="partial",
                sources=[self.human.entity_id],
                targets=[self.agent_a.entity_id],
                items=["mission"],
                proposer=self.human.entity_id,
            )
        self.assertEqual(ctx.exception.code, "IMPERSONATION")

    def test_succession_freeze_and_aurum(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_succession(
                mode="partial",
                sources=[self.agent_a.entity_id],
                targets=[self.agent_b.entity_id],
                items=["mission"],
                proposer=self.human.entity_id,
                congress_id="cng_frozen",
            )
        self.assertEqual(ctx.exception.code, "FROZEN")
        vita = self.ids.register(SubjectKind.AGENT, "vita-holder", isolation="aurum_vita")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_succession(
                mode="partial",
                sources=[vita.entity_id],
                targets=[self.agent_b.entity_id],
                items=["mission"],
                proposer=self.human.entity_id,
            )
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_handoff_rejects_secret_payload(self) -> None:
        case = self.engine.propose_succession(
            mode="partial",
            sources=[self.agent_a.entity_id],
            targets=[self.agent_b.entity_id],
            items=["content"],
            proposer=self.human.entity_id,
        )
        self.engine.verify_succession_provenance(case["case_id"], rights_ok=True, conflict=False)
        self.engine.approve_succession(case["case_id"], self.human.entity_id)
        self.engine.accept_succession(case["case_id"], self.agent_a.entity_id)
        self.engine.accept_succession(case["case_id"], self.agent_b.entity_id)
        with self.assertRaises(CongressError) as ctx:
            self.engine.isolate_handoff(case["case_id"], {"private_key": "nope"})
        self.assertEqual(ctx.exception.code, "FORBIDDEN_ITEM")

    def test_genesis_does_not_inherit_and_blocks_loops(self) -> None:
        case = self.engine.propose_genesis(
            congress_id="cng_live",
            proposer=self.human.entity_id,
            kind="agent",
            display="NewAgent",
            relation="delegated",
            parent_delegation=["participate"],
            budget_reserved=2,
        )
        self.engine.approve_genesis(case["case_id"], self.human.entity_id, constitution_allows=True)
        self.engine.reserve_genesis_budget(case["case_id"], available=2)
        newbie = self.ids.register(SubjectKind.AGENT, "NewAgent")
        registered = self.engine.register_genesis_identity(case["case_id"], newbie.entity_id)
        self.assertEqual(registered["status"], "identity_registered")
        lineage = [row for row in self.engine.lineage if row.get("case_id") == case["case_id"]][-1]
        self.assertFalse(lineage["inherits_membership"])
        self.assertFalse(lineage["inherits_keys"])
        self.assertFalse(lineage["inherits_balance"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.certify_genesis_capability(case["case_id"], self.human.entity_id)
        self.assertEqual(ctx.exception.code, "SEPARATION")
        certified = self.engine.certify_genesis_capability(case["case_id"], self.agent_c.entity_id)
        self.assertTrue(certified["capability_certified"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_live",
                proposer=self.human.entity_id,
                kind="agent",
                display="NewAgent",
                relation="delegated",
                parent_delegation=["participate"],
                budget_reserved=2,
            )
        self.assertEqual(ctx.exception.code, "DUPLICATE_GENESIS")

    def test_genesis_recursion_escalation_budget_freeze_aurum(self) -> None:
        parent = self.engine.propose_genesis(
            congress_id="cng_live",
            proposer=self.human.entity_id,
            kind="project",
            display="P1",
            relation="co_created",
            parent_delegation=["task"],
            budget_reserved=1,
        )
        child = self.engine.propose_genesis(
            congress_id="cng_live",
            proposer=self.human.entity_id,
            kind="project",
            display="P2",
            relation="co_created",
            parent_delegation=["task"],
            budget_reserved=1,
            parent_genesis_id=parent["case_id"],
        )
        grand = self.engine.propose_genesis(
            congress_id="cng_live",
            proposer=self.human.entity_id,
            kind="project",
            display="P3",
            relation="co_created",
            parent_delegation=["task"],
            budget_reserved=1,
            parent_genesis_id=child["case_id"],
        )
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_live",
                proposer=self.human.entity_id,
                kind="project",
                display="P4",
                relation="co_created",
                parent_delegation=["task"],
                budget_reserved=1,
                parent_genesis_id=grand["case_id"],
            )
        self.assertEqual(ctx.exception.code, "RECURSION")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_live",
                proposer=self.human.entity_id,
                kind="agent",
                display="Esc",
                relation="delegated",
                parent_delegation=["admin"],
                budget_reserved=1,
            )
        self.assertEqual(ctx.exception.code, "ESCALATION")
        poor = self.engine.propose_genesis(
            congress_id="cng_live",
            proposer=self.human.entity_id,
            kind="plugin",
            display="Plug",
            relation="authorized_independent",
            parent_delegation=["task"],
            budget_reserved=9,
        )
        self.engine.approve_genesis(poor["case_id"], self.human.entity_id, constitution_allows=True)
        with self.assertRaises(CongressError) as ctx:
            self.engine.reserve_genesis_budget(poor["case_id"], available=1)
        self.assertEqual(ctx.exception.code, "BUDGET")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_frozen",
                proposer=self.human.entity_id,
                kind="agent",
                display="Frozen",
                relation="delegated",
                parent_delegation=["task"],
                budget_reserved=1,
            )
        self.assertEqual(ctx.exception.code, "FROZEN")
        with self.assertRaises(CongressError) as ctx:
            self.engine.propose_genesis(
                congress_id="cng_live",
                proposer=self.human.entity_id,
                kind="agent",
                display="aurum-child",
                relation="delegated",
                parent_delegation=["task"],
                budget_reserved=1,
                isolation="aurum_vita",
            )
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_certamen_gates_isolation_evidence_proxy_spend(self) -> None:
        comp = self.engine.publish_competition(
            domain_id="dom_a",
            publisher=self.human.entity_id,
            requirement="need a verifier",
            budget_reserved=4,
        )
        body = "proposal-one"
        digest = hashlib.sha256(
            __import__("json").dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()
        ).hexdigest()
        # evidence uses the same _sha as engine: json.dumps of the body string
        from UniversalCongress.phase5 import _sha

        digest = _sha(body)
        prop = self.engine.submit_proposal(
            comp["competition_id"],
            submitter=self.agent_a.entity_id,
            body=body,
            evidence_sha256=digest,
            domain_id="dom_a",
        )
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_proposal(
                comp["competition_id"],
                submitter=self.agent_b.entity_id,
                body="other",
                evidence_sha256="deadbeef",
                domain_id="dom_a",
            )
        self.assertEqual(ctx.exception.code, "EVIDENCE")
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_proposal(
                comp["competition_id"],
                submitter=self.agent_b.entity_id,
                body="cross",
                evidence_sha256=_sha("cross"),
                domain_id="dom_b",
            )
        self.assertEqual(ctx.exception.code, "DOMAIN")
        with self.assertRaises(CongressError) as ctx:
            self.engine.read_proposal(comp["competition_id"], prop["proposal_id"], "dom_b")
        self.assertEqual(ctx.exception.code, "DOMAIN")
        with self.assertRaises(CongressError) as ctx:
            self.engine.score_proposal(comp["competition_id"], prop["proposal_id"], 0.9)
        self.assertEqual(ctx.exception.code, "GATE")
        with self.assertRaises(CongressError) as ctx:
            self.engine.run_safety_gates(comp["competition_id"], safety_ok=True, regression_ok=False)
        self.assertEqual(ctx.exception.code, "GATE")
        self.engine.run_safety_gates(comp["competition_id"], safety_ok=True, regression_ok=True)
        self.engine.score_proposal(comp["competition_id"], prop["proposal_id"], 0.9)
        body2 = "proposal-two"
        prop2 = self.engine.submit_proposal(
            comp["competition_id"],
            submitter=self.agent_b.entity_id,
            body=body2,
            evidence_sha256=_sha(body2),
            domain_id="dom_a",
        )
        self.engine.score_proposal(comp["competition_id"], prop2["proposal_id"], 0.8)
        accepted = self.engine.accept_qualified(
            comp["competition_id"],
            self.agent_c.entity_id,
            [prop["proposal_id"], prop2["proposal_id"]],
            fuse=False,
        )
        self.assertTrue(accepted["coexistence"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.accept_qualified(
                comp["competition_id"],
                self.agent_c.entity_id,
                [prop["proposal_id"], prop2["proposal_id"]],
            )
        self.assertEqual(ctx.exception.code, "DOUBLE_SPEND")
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_proposal(
                comp["competition_id"],
                submitter=self.human.entity_id,
                body="team",
                evidence_sha256=_sha("team"),
                domain_id="dom_a",
                congress_id="cng_live",
            )
        self.assertEqual(ctx.exception.code, "PROXY")
        with self.assertRaises(CongressError) as ctx:
            self.engine.submit_proposal(
                comp["competition_id"],
                submitter=self.agent_a.entity_id,
                body="secret",
                evidence_sha256=_sha("secret"),
                domain_id="dom_a",
                shared_private=True,
            )
        self.assertEqual(ctx.exception.code, "PRIVATE")

    def test_persistence_roundtrip(self) -> None:
        out = self._compose()
        again = Phase5Engine(self.root / "p5", principals=self.ids.principals)
        self.assertIn(out["composite_id"], again.composites)
        self.assertEqual(again.snapshot()["phase5_status"], "candidate_local")
        grant = self.engine.grant_capability(self.agent_b.entity_id, self.agent_a.entity_id, "review")
        self.engine.revoke_capability(grant["grant_id"])
        with self.assertRaises(CongressError) as ctx:
            self.engine.invoke_composite(out["composite_id"], self.agent_a.entity_id, "review", owner_grant=True)
        self.assertEqual(ctx.exception.code, "GRANT")


if __name__ == "__main__":
    unittest.main()
