"""Synthetic authorization tests only; these do not count as real Agent acceptance."""
import concurrent.futures
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from Platform.vlens_control import (APPLICATION_ID, SCHEMA_VERSION, BudgetExceeded,
                                    CAPABILITIES, Conflict, ControlStore, Denied,
                                    UnsupportedDatabase)


class ControlStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "control.sqlite3"
        self.store = ControlStore(self.path)
        self.owner = self.store.create_room("Test owner", call_limit=2)
        self.agent = self.store.register(self.owner["session"], "agent", "Synthetic agent identity",
                                         ["task.execute", "task.review", "model.invoke", "memory.read_shared"])
        self.app = self.store.register(self.owner["session"], "application", "Synthetic app identity", ["task.review"])

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def assigned(self):
        return self.store.assign(self.owner["session"], "test-job", self.agent["id"], "Test objective")

    def submitted(self):
        task = self.assigned()
        self.store.claim(self.agent["session"], task)
        self.store.submit(self.agent["session"], task, "a" * 64, "test-claim-not-real-execution")
        return task

    def test_kinds_and_roles_are_independent(self):
        self.assertEqual(self.owner["kind"], "human")
        self.assertEqual(self.agent["kind"], "agent")
        self.assertEqual(self.app["kind"], "application")
        self.assertEqual(self.agent["role"], "member")
        self.assertEqual(self.app["role"], "member")

    def test_member_cannot_register_or_forge_caller(self):
        for token in [self.agent["session"], self.agent["id"], "invented-token"]:
            with self.assertRaises(Denied):
                self.store.register(token, "agent", "Privilege escalation", CAPABILITIES)
        with self.assertRaises(ValueError):
            self.store.register(self.owner["session"], "agent", "Unknown grant", ["shell.all"])

    def test_cross_room_task_assignment_read_review_and_revoke_rejected(self):
        other = self.store.create_room("Other room")
        task = self.submitted()
        with self.assertRaises(Denied):
            self.store.assign(other["session"], "key", self.agent["id"], "Cross room")
        with self.assertRaises(Denied):
            self.store.task(other["session"], task)
        with self.assertRaises(Denied):
            self.store.review(other["session"], task, "approve_claim", "Cross room")
        with self.assertRaises(Denied):
            self.store.revoke(other["session"], self.agent["id"])

    def test_capabilities_prevent_execution_and_shared_memory_writes(self):
        task = self.assigned()
        with self.assertRaises(Denied):
            self.store.claim(self.app["session"], task)
        with self.assertRaises(Denied):
            self.store.assign(self.agent["session"], "key", self.agent["id"], "Not allowed")
        with self.assertRaises(Denied):
            self.store.memory(self.agent["session"], "name", "room", "No write grant")

    def test_task_idempotency_and_state_transitions(self):
        task = self.assigned()
        self.assertEqual(task, self.assigned())
        with self.assertRaises(Conflict):
            self.store.assign(self.owner["session"], "test-job", self.agent["id"], "Different objective")
        with self.assertRaises(Conflict):
            self.store.submit(self.agent["session"], task, "a" * 64, "claim")
        self.store.claim(self.agent["session"], task)
        self.store.claim(self.agent["session"], task)
        self.store.submit(self.agent["session"], task, "a" * 64, "claim")
        self.store.submit(self.agent["session"], task, "a" * 64, "claim")
        with self.assertRaises(Conflict):
            self.store.submit(self.agent["session"], task, "b" * 64, "changed")
        self.assertEqual(self.store.task(self.owner["session"], task)["state"], "submitted")

    def test_independent_review_does_not_claim_verified_execution(self):
        task = self.submitted()
        with self.assertRaises(Denied):
            self.store.review(self.agent["session"], task, "approve_claim", "Self approval")
        self.store.review(self.app["session"], task, "approve_claim", "Synthetic review")
        self.store.review(self.app["session"], task, "approve_claim", "Synthetic review")
        result = self.store.task(self.owner["session"], task)
        self.assertEqual(result["state"], "reviewed")
        self.assertFalse(result["execution_verified"])
        self.assertFalse(result["receipt"]["execution_verified"])
        with self.assertRaises(Conflict):
            self.store.claim(self.agent["session"], task)

    def test_revoke_invalidates_every_operation_immediately(self):
        task = self.assigned()
        self.store.claim(self.agent["session"], task)
        self.store.revoke(self.owner["session"], self.agent["id"])
        operations = [lambda: self.store.claim(self.agent["session"], task),
                      lambda: self.store.task(self.agent["session"], task),
                      lambda: self.store.submit(self.agent["session"], task, "a" * 64, "claimed"),
                      lambda: self.store.memory(self.agent["session"], "private"),
                      lambda: self.store.reserve_call(self.agent["session"], "key", "provider")]
        for operation in operations:
            with self.assertRaises(Denied):
                operation()

    def test_capable_member_still_cannot_claim_another_assignment(self):
        other = self.store.register(self.owner["session"], "agent", "Other synthetic identity", ["task.execute"])
        task = self.assigned()
        with self.assertRaises(Denied):
            self.store.claim(other["session"], task)
        self.store.claim(self.agent["session"], task)
        with self.assertRaises(Denied):
            self.store.submit(other["session"], task, "a" * 64, "Hijacked")

    def test_session_expiry(self):
        self.store.db.execute("UPDATE members SET expires=0 WHERE id=?", (self.agent["id"],))
        with self.assertRaises(Denied):
            self.store.memory(self.agent["session"], "key")

    def test_call_budget_and_idempotency(self):
        session = self.agent["session"]
        self.assertTrue(self.store.reserve_call(session, "request-1", "provider-a"))
        self.assertFalse(self.store.reserve_call(session, "request-1", "provider-a"))
        with self.assertRaises(Conflict):
            self.store.reserve_call(session, "request-1", "provider-b")
        self.assertTrue(self.store.reserve_call(session, "request-2", "provider-a"))
        with self.assertRaises(BudgetExceeded):
            self.store.reserve_call(session, "request-3", "provider-a")
        self.assertFalse(self.store.reserve_call(session, "request-1", "provider-a"))

    def test_concurrent_budget_reservations_across_connections(self):
        def reserve(index):
            connection = ControlStore(self.path)
            try:
                return connection.reserve_call(self.agent["session"], "concurrent-"+str(index), "provider")
            except BudgetExceeded:
                return False
            finally:
                connection.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reserve, range(20)))
        self.assertEqual(sum(results), 2)
        events = self.store.audit(self.owner["session"])
        self.assertEqual(sum(e["kind"] == "budget.reserved" for e in events), 2)

    def test_private_and_shared_memory_isolation(self):
        self.store.memory(self.owner["session"], "secret", value="Owner private")
        self.assertIsNone(self.store.memory(self.agent["session"], "secret"))
        self.store.memory(self.agent["session"], "secret", value="Agent private")
        self.assertEqual(self.store.memory(self.owner["session"], "secret"), "Owner private")
        self.store.memory(self.owner["session"], "topic", "room", "Room shared")
        self.assertEqual(self.store.memory(self.agent["session"], "topic", "room"), "Room shared")
        with self.assertRaises(Denied):
            self.store.memory(self.app["session"], "topic", "room")
        other = self.store.create_room("Other room")
        self.assertIsNone(self.store.memory(other["session"], "topic", "room"))

    def test_restart_persists_tasks_budget_and_audit_without_plaintext_session(self):
        task = self.submitted()
        self.store.reserve_call(self.agent["session"], "request", "provider")
        self.store.close()
        self.store = ControlStore(self.path)
        self.assertEqual(self.store.task(self.owner["session"], task)["state"], "submitted")
        self.assertFalse(self.store.reserve_call(self.agent["session"], "request", "provider"))
        dump = "\n".join(self.store.db.iterdump())
        for member in [self.owner, self.agent, self.app]:
            self.assertNotIn(member["session"], dump)
        events = self.store.audit(self.owner["session"])
        self.assertEqual([e["seq"] for e in events], sorted({e["seq"] for e in events}))
        self.assertTrue(all(json.loads(e["detail"]) is not None for e in events))
        with self.assertRaises(Denied):
            self.store.audit(self.agent["session"])

    def test_existing_unmarked_database_rejected_without_modification(self):
        foreign_path = Path(self.directory.name) / "existing-meeting.sqlite3"
        with closing(sqlite3.connect(foreign_path)) as foreign, foreign:
            foreign.execute("CREATE TABLE rooms(id TEXT PRIMARY KEY, original_data TEXT)")
            foreign.execute("INSERT INTO rooms VALUES('room','must remain unchanged')")
        before = foreign_path.read_bytes()
        with self.assertRaises(UnsupportedDatabase):
            ControlStore(foreign_path)
        self.assertEqual(foreign_path.read_bytes(), before)
        self.assertFalse(Path(str(foreign_path) + "-wal").exists())
        with closing(sqlite3.connect(foreign_path)) as foreign, foreign:
            self.assertEqual(foreign.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(foreign.execute("SELECT original_data FROM rooms").fetchone()[0], "must remain unchanged")

    def test_unknown_schema_version_rejected_without_modification(self):
        future_path = Path(self.directory.name) / "future.sqlite3"
        with closing(sqlite3.connect(future_path)) as future, future:
            future.execute("PRAGMA application_id=" + str(APPLICATION_ID))
            future.execute("PRAGMA user_version=" + str(SCHEMA_VERSION + 1))
            future.execute("CREATE TABLE future_table(value TEXT)")
        before = future_path.read_bytes()
        with self.assertRaises(UnsupportedDatabase):
            ControlStore(future_path)
        self.assertEqual(future_path.read_bytes(), before)
        self.assertFalse(Path(str(future_path) + "-wal").exists())

    def test_owned_schema_marker_survives_reopen(self):
        self.assertEqual(self.store.db.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)
        self.assertEqual(self.store.db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.store.close()
        self.store = ControlStore(self.path)
        self.assertEqual(len(self.store.audit(self.owner["session"])), 3)

    def test_concurrent_first_initialization_preserves_single_schema(self):
        fresh_path = Path(self.directory.name) / "concurrent-first-open.sqlite3"
        def initialize(index):
            store = ControlStore(fresh_path)
            try:
                return store.create_room("Initializer " + str(index))["room"]
            finally:
                store.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            rooms = list(pool.map(initialize, range(8)))
        self.assertEqual(len(set(rooms)), 8)
        with closing(sqlite3.connect(fresh_path)) as check, check:
            self.assertEqual(check.execute("SELECT count(*) FROM rooms").fetchone()[0], 8)
            self.assertEqual(check.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)


if __name__ == "__main__":
    unittest.main()
