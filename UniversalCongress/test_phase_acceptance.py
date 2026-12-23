"""Phase 5 and Phase 6 Mac acceptance runner."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from UniversalCongress.native_host import NativeCongressHost
from UniversalCongress.phase_acceptance import accepted_status, run_phase_acceptance


class TestPhaseAcceptance(unittest.TestCase):
    def test_acceptance_passes_and_status_follows_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = run_phase_acceptance(root, include_mac=False)
            failed = [row for row in report["phase5"]["gates"] + report["phase6"]["gates"] if not row["ok"]]
            self.assertEqual(failed, [])
            self.assertTrue(report["phase5"]["ok"])
            self.assertTrue(report["phase6"]["ok"])
            self.assertFalse(report["production_clearance"])
            self.assertEqual(accepted_status(root, "phase5"), "accepted_local")
            self.assertEqual(accepted_status(root, "phase6"), "accepted_local")
            host = NativeCongressHost(root)
            flags = host.flags()
            self.assertEqual(flags["phase5_status"], "accepted_local")
            self.assertEqual(flags["phase6_status"], "accepted_local")
            self.assertFalse(flags["production_clearance"])
            (root / "phase_acceptance.json").write_text("{}", encoding="utf-8")
            self.assertEqual(accepted_status(root, "phase5"), "candidate_local")


if __name__ == "__main__":
    unittest.main()
