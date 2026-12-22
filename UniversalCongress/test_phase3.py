"""Unit tests for Phase 3 SPECTRUM orchestrator (no live MeetingService required)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from .engine import CongressError
from .spectrum_congress import RIGHTS, SpectrumCongress, rights_allows


class TestSpectrumCongress(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.hub = SpectrumCongress(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_refuse_attachment(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self.hub.register_file_subject("x", "o", "a.bin", ["READ"], is_attachment_upload=True)
        self.assertEqual(ctx.exception.code, "NOT_FILE_SUBJECT")

    def test_rights_no_escalation(self) -> None:
        self.assertFalse(rights_allows(RIGHTS["READ"], RIGHTS["WRITE"]))
        self.assertFalse(rights_allows(RIGHTS["WRITE"], RIGHTS["GRANT"]))
        self.assertFalse(rights_allows(RIGHTS["ADMIN"], RIGHTS["READ"]))

    def test_projections_and_revoke(self) -> None:
        self.hub.register_file_subject("f1", "owner", "c.prsm", ["provide"])
        self.hub.wake("f1", "owner")
        self.hub.set_grant("alice", "public", RIGHTS["READ"])
        self.hub.set_grant("alice", "restricted", RIGHTS["READ"])
        self.hub.set_grant("bob", "public", RIGHTS["READ"])
        self.assertEqual(self.hub.receive_request("f1", "restricted", "alice")["code"], "Ok")
        with self.assertRaises(CongressError):
            self.hub.receive_request("f1", "restricted", "bob")
        self.hub.autonomia_apply(
            owner_ceiling_partitions={"public", "restricted"},
            partition="restricted",
            subject="bob",
            kind="temp",
            model_approve=True,
        )
        self.assertEqual(self.hub.receive_request("f1", "restricted", "bob")["code"], "Ok")
        self.hub.clear_grant("bob", "restricted")
        with self.assertRaises(CongressError):
            self.hub.receive_request("f1", "restricted", "bob")

    def test_autonomia_ceiling(self) -> None:
        d = self.hub.autonomia_apply(
            owner_ceiling_partitions={"public"},
            partition="private",
            subject="x",
            kind="temp",
            model_approve=True,
        )
        self.assertEqual(d["decision"], "Deny")

    def test_selective_and_derived(self) -> None:
        self.hub.create_topic("m1", "t1")
        self.hub.topic_add_member("t1", "alice")
        env = self.hub.disclose(
            "alice",
            "SECRET",
            audience_rule="topic",
            audience=["alice", "bob", "chair"],
            authorized={"alice", "bob"},
            topic_id="t1",
            chair="chair",
        )
        self.assertEqual(self.hub.open_envelope(env.envelope_id, "alice"), "SECRET")
        with self.assertRaises(CongressError):
            self.hub.open_envelope(env.envelope_id, "chair")
        art = self.hub.derive("ai_context", "restricted", "CTX", ["alice"])
        with self.assertRaises(CongressError):
            self.hub.read_derived(art, "bob")

    def test_revoke_survives_hibernate(self) -> None:
        self.hub.register_file_subject("f1", "owner", "c.prsm", ["provide"])
        tok = self.hub.invite_to_meeting("f1", "m1")
        self.hub.authorize("f1", tok, "m1")
        self.hub.revoke_authorization("owner", "f1", tok)
        self.hub.hibernate("f1")
        self.hub.restore("f1")
        with self.assertRaises(CongressError) as ctx:
            self.hub.authorize("f1", tok, "m1")
        self.assertEqual(ctx.exception.code, "REVOKED")


if __name__ == "__main__":
    unittest.main()
