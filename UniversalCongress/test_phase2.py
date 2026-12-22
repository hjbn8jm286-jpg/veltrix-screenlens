"""Phase 2 unit tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from UniversalCongress.identity import IdentityRegistry, SubjectKind, refuse_string_as_vid
from UniversalCongress.persona_congress import PersonaCongressHub
from UniversalCongress.engine import CongressError


class TestPersonaCongress(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ed25519_attest_roundtrip(self) -> None:
        reg = IdentityRegistry(self.root / "id")
        p = reg.register(SubjectKind.HUMAN, "T", scopes=("participate",))
        proof = reg.authenticate(p.entity_id)
        got = reg.verify_proof(proof)
        self.assertEqual(got.entity_id, p.entity_id)
        self.assertFalse(got.native_vid)

    def test_refuse_string_vid(self) -> None:
        self.assertFalse(refuse_string_as_vid("abc")["accepted"])

    def test_duplicate_convene(self) -> None:
        hub = PersonaCongressHub(self.root / "h")
        a = hub.register_subject(SubjectKind.HUMAN, "A", scopes=("participate", "convene", "admin"), budget_units=3)
        b = hub.register_subject(SubjectKind.AGENT, "B", scopes=("participate",), budget_units=1)
        proof = hub.attest(a["entity_id"])
        hub.convene(proof, "proposal", "M1", [b["entity_id"]])
        with self.assertRaises(CongressError) as ctx:
            hub.convene(hub.attest(a["entity_id"]), "proposal", "M1", [b["entity_id"]])
        self.assertEqual(ctx.exception.code, "DUPLICATE_CONVENE")

    def test_file_kind_not_implemented(self) -> None:
        hub = PersonaCongressHub(self.root / "h2")
        with self.assertRaises(ValueError):
            hub.register_subject(SubjectKind.FILE, "F")


if __name__ == "__main__":
    unittest.main()
