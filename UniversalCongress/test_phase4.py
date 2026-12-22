"""Unit tests for Phase 4 PROMETHEUS (no live MeetingService required)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from .engine import CongressError, UniversalCongress
from .prometheus import ExecutorKind, PrometheusEngine, WorkflowNodeKind


class TestPrometheus(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.eng = UniversalCongress(root / "store")
        created = self.eng.create("t", "Admin", template="single_admin")
        self.admin = created["admin_entity"]
        self.bob = self.eng.join("Bob", self.admin)["entity_id"]
        self.topic = self.eng.discuss_and_resolve(self.admin, "t1", "ok")["topic_id"]
        self.prom = PrometheusEngine(self.eng, root / "prom")
        self.tip = "081df74"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unapproved_cannot_execute(self) -> None:
        d = self.prom.propose_decision(
            self.bob, self.topic, rationale="chat", goal="x", acceptance="y", budget_cap=1
        )
        with self.assertRaises(CongressError) as ctx:
            self.prom.refuse_unapproved_execute(d.decision_id)
        self.assertEqual(ctx.exception.code, "UNAUTHORIZED")

    def test_contract_lock_and_delivery(self) -> None:
        d = self.prom.propose_decision(
            self.bob, self.topic, rationale="r", goal="checksum", acceptance="sha", budget_cap=5
        )
        self.prom.approve_decision(self.admin, d.decision_id)
        c = self.prom.draft_contract(
            d.decision_id,
            delegator=self.admin,
            executor=self.bob,
            executor_kind=ExecutorKind.DETERMINISTIC,
            task_body="work",
            info_scopes=["public"],
            resource_limit=2,
            prisma_tip=self.tip,
        )
        self.prom.approve_contract(self.admin, c.contract_id)
        with self.assertRaises(CongressError):
            self.prom.mutate_approved_contract(c.contract_id, "nope")
        art = self.prom.execute_deterministic(self.bob, c.contract_id)
        self.assertGreater(art.bytes_len, 0)
        ver = self.prom.verify_independent(self.admin, art.artifact_id)
        self.assertTrue(ver.passed)
        self.assertFalse(ver.formal_veritas)
        with self.assertRaises(CongressError):
            self.prom.execute_deterministic(self.bob, c.contract_id)

    def test_budget_and_separation(self) -> None:
        d = self.prom.propose_decision(
            self.bob, self.topic, rationale="r", goal="g", acceptance="a", budget_cap=1
        )
        self.prom.approve_decision(self.admin, d.decision_id)
        with self.assertRaises(CongressError) as ctx:
            self.prom.draft_contract(
                d.decision_id,
                delegator=self.admin,
                executor=self.bob,
                executor_kind=ExecutorKind.DETERMINISTIC,
                task_body="x",
                info_scopes=["public"],
                resource_limit=9,
                prisma_tip=self.tip,
            )
        self.assertEqual(ctx.exception.code, "BUDGET")

    def test_workflow_dependency(self) -> None:
        n1 = self.prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["a"])
        with self.assertRaises(CongressError) as ctx:
            self.prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["b"], depends_on=["missing"])
        self.assertEqual(ctx.exception.code, "DEPENDENCY")
        n2 = self.prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["b"], depends_on=[n1.node_id])
        self.prom.workflows[n1.node_id].depends_on = [n2.node_id]
        with self.assertRaises(CongressError) as ctx:
            self.prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["c"], depends_on=[n1.node_id])
        self.assertEqual(ctx.exception.code, "RECURSION")


if __name__ == "__main__":
    unittest.main()
