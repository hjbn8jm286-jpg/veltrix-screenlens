"""Synthetic protocol tests; not real Agent or VOS acceptance evidence."""
import concurrent.futures
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from Genesis.protocol import APPLICATION_ID, CapacityExceeded, Conflict, Denied, RoomLedger


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/"genesis.sqlite3"
        self.ledger = RoomLedger(self.path)
        self.room = self.ledger.create_room("Synthetic test room")
        self.a = self.register("agent", "A")
        self.b = self.register("agent", "B")
        self.ledger.join(self.a["token"])
        self.ledger.join(self.b["token"])

    def register(self, kind, name, room=None):
        return self.ledger.register((room or self.room)["admin_token"], kind, name,
                                    {"model": "test-only"}, "/test/"+name, "memory:"+name)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def test_independent_types_ids_roles_and_tokens(self):
        human = self.register("human", "Human")
        app = self.register("application", "App")
        participants = self.ledger.state(self.room["admin_token"])["participants"]
        self.assertEqual(len({p["id"] for p in participants}), 4)
        self.assertEqual({p["kind"] for p in participants}, {"human", "agent", "application"})
        dump = "\n".join(self.ledger.db.iterdump())
        for token in [human["token"], app["token"], self.a["token"], self.room["admin_token"]]:
            self.assertNotIn(token, dump)
        with self.assertRaises(Denied):
            self.ledger.events(self.a["token"])

    def test_join_leave_and_publish_authorization(self):
        self.ledger.leave(self.a["token"])
        with self.assertRaises(Denied):
            self.ledger.publish(self.a["token"], "discussion", "No membership", "r1")
        self.ledger.join(self.a["token"])
        self.ledger.publish(self.a["token"], "discussion", "Joined", "r1")
        for token in [self.a["id"], "forged-token", self.room["admin_token"]]:
            with self.assertRaises(Denied):
                self.ledger.join(token)

    def test_order_reply_idempotency_and_collision(self):
        first = self.ledger.publish(self.a["token"], "proposal", {"objective": "real requirement would go here"}, "r1")
        second = self.ledger.publish(self.b["token"], "discussion", "Reply", "r1", first["id"])
        self.assertEqual(self.ledger.publish(self.b["token"], "discussion", "Reply", "r1", first["id"]), second)
        self.assertGreater(second["sequence"], first["sequence"])
        with self.assertRaises(Conflict):
            self.ledger.publish(self.b["token"], "discussion", "Changed", "r1", first["id"])
        with self.assertRaises(Denied):
            self.ledger.publish(self.b["token"], "discussion", "Wrong reply", "r2", "unknown")

    def test_cross_room_reply_and_runtime_binding_rejected(self):
        other = self.ledger.create_room("Other")
        foreign = self.register("agent", "Foreign", other)
        self.ledger.join(foreign["token"])
        first = self.ledger.publish(foreign["token"], "proposal", "Other room", "r1")
        with self.assertRaises(Denied):
            self.ledger.publish(self.a["token"], "discussion", "Cross room", "r1", first["id"])
        with self.assertRaises(Denied):
            self.ledger.bind_runtime(other["admin_token"], self.a["id"], "task", "session", "/tmp/test")
        self.assertNotIn(first, self.ledger.events(self.room["admin_token"]))

    def test_unknown_protocol_kind_and_secret_config_rejected(self):
        with self.assertRaises(ValueError):
            RoomLedger(Path(self.tmp.name)/"bad.sqlite3", protocol="vlens/future")
        self.assertFalse((Path(self.tmp.name)/"bad.sqlite3").exists())
        with self.assertRaises(ValueError):
            self.register("fake-agent", "Wrong")
        with self.assertRaises(ValueError):
            self.ledger.publish(self.a["token"], "execute_shell", "not authorized", "bad")
        with self.assertRaises(ValueError):
            self.ledger.register(self.room["admin_token"], "agent", "Unsafe config", {"nested": {"api_key": "do-not-store"}}, "/tmp/x", "mem:x")

    def test_runtime_observation_is_not_execution_proof(self):
        args = (self.room["admin_token"], self.a["id"], "task1", "native-session", "/test/a")
        receipt = self.ledger.bind_runtime(*args)
        self.assertEqual(receipt, self.ledger.bind_runtime(*args))
        self.assertFalse(receipt["execution_verified"])
        with self.assertRaises(Conflict):
            self.ledger.bind_runtime(self.room["admin_token"], self.a["id"], "task1", "changed", "/test/a")

    def test_core_revocation_and_admin_authority_are_reused(self):
        member = self.ledger.core._member(self.a["token"])
        self.assertEqual(member["id"], self.a["id"])
        self.assertEqual(member["role"], "member")
        self.assertEqual(member["capabilities"], "[]")
        self.ledger.core.revoke(self.room["admin_token"], self.a["id"])
        with self.assertRaises(Denied):
            self.ledger.publish(self.a["token"], "discussion", "revoked", "r1")

    def test_participant_cannot_forge_host_origin(self):
        published = self.ledger.publish(self.a["token"], "status", {"adapter_observation": True}, "runtime-fake")
        self.assertEqual(published["origin"], "participant")
        self.ledger.bind_runtime(self.room["admin_token"], self.a["id"], "task-observed", "session-observed", "/test/a")
        observation = self.ledger.events(self.room["admin_token"])[-1]
        self.assertEqual(observation["origin"], "host")
        self.assertFalse(observation["body"]["execution_verified"])

    def test_event_size_and_room_quotas_and_emergency_stop(self):
        with self.assertRaises(CapacityExceeded):
            self.ledger.publish(self.a["token"], "discussion", "x"*16385, "large")
        self.ledger.db.execute("UPDATE genesis_rooms SET max_events=2 WHERE id=?", (self.room["id"],))
        with self.assertRaises(CapacityExceeded):
            self.ledger.publish(self.a["token"], "discussion", "over quota", "over")
        stopped = self.ledger.stop(self.room["admin_token"])
        self.assertTrue(stopped["stopped"])
        self.assertFalse(stopped["external_tasks_cancelled"])
        self.assertFalse(self.ledger.leave(self.a["token"])["joined"])
        with self.assertRaises(Denied):
            self.ledger.join(self.a["token"])
        with self.assertRaises(Denied):
            self.ledger.publish(self.b["token"], "discussion", "stopped", "stopped")
        self.assertTrue(self.ledger.state(self.room["admin_token"])["stopped"])

    def test_concurrent_events_are_atomic_and_bounded(self):
        self.ledger.db.execute("UPDATE genesis_rooms SET max_events=5 WHERE id=?", (self.room["id"],))
        def publish(index):
            ledger = RoomLedger(self.path)
            try:
                ledger.publish(self.a["token"], "discussion", {"i": index}, "r"+str(index))
                return True
            except CapacityExceeded:
                return False
            finally:
                ledger.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            self.assertEqual(sum(pool.map(publish, range(10))), 3)
        self.assertEqual([e["sequence"] for e in self.ledger.events(self.room["admin_token"])], [1,2,3,4,5])

    def test_reopen_preserves_messages_and_stop(self):
        event = self.ledger.publish(self.a["token"], "decision", "Test decision", "decision")
        self.ledger.stop(self.room["admin_token"])
        self.ledger.close()
        self.ledger = RoomLedger(self.path)
        self.assertEqual(self.ledger.events(self.room["admin_token"])[-1], event)
        self.assertTrue(self.ledger.state(self.room["admin_token"])["stopped"])

    def test_foreign_and_future_databases_unchanged(self):
        for name, marked in [("foreign",False),("future",True)]:
            path = Path(self.tmp.name)/(name+".sqlite3")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE valuable(data TEXT)")
                db.execute("INSERT INTO valuable VALUES('keep')")
                if marked:
                    db.execute("PRAGMA application_id="+str(APPLICATION_ID))
                    db.execute("PRAGMA user_version=999")
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                RoomLedger(path)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(Path(str(path)+"-wal").exists())


if __name__ == "__main__":
    unittest.main()
