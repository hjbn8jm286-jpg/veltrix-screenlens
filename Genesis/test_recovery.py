"""Synthetic recovery/approval guards only; never invokes a real hub task."""
import json
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from .hub_adapter import HubAdapter
from .run import call, recover_failed, save_turn_input
from .export import export


class RecoveryTests(unittest.TestCase):
    def state(self, folder):
        return {"stage": "review", "round": 0, "turns": [], "status": "blocked",
                "pending": {"role": "C", "task_id": "Tfake"},
                "participants": {"C": {"adapter": "synthetic", "workspace": str(folder),
                                        "cwd": "", "session": "", "id": "synthetic-id", "token": "synthetic-token"}}}

    def test_recovery_refuses_nonfailed_and_unapproved_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for status in ["completed", "accepted", "running", "queued", "awaiting_approval", "cancelled"]:
                adapter = mock.Mock()
                adapter.current.return_value = {"status": status, "error_kind": "timeout"}
                with mock.patch("Genesis.run.HubAdapter", return_value=adapter):
                    with self.assertRaises(RuntimeError):
                        recover_failed(folder, self.state(folder), "Synthetic inspected recovery")
                adapter.submit.assert_not_called()
                adapter.execute.assert_not_called()
            self.assertFalse((folder/"room.sqlite3").exists())

    def test_recovery_refuses_missing_observed_session_or_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for fields in [{}, {"native_session": "observed"}, {"native_cwd": str(folder)}]:
                adapter = mock.Mock()
                adapter.current.return_value = dict(status="failed", error_kind="timeout", **fields)
                with mock.patch("Genesis.run.HubAdapter", return_value=adapter):
                    with self.assertRaises(RuntimeError):
                        recover_failed(folder, self.state(folder), "Synthetic inspection")
                adapter.submit.assert_not_called()
            self.assertFalse((folder/"room.sqlite3").exists())

    def test_recovery_refuses_changed_session_or_unrelated_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state = self.state(folder)
            state["participants"]["C"]["session"] = "original-session"
            adapter = mock.Mock()
            adapter.current.return_value = {"status": "failed", "error_kind": "timeout",
                                            "native_session": "different-session", "native_cwd": str(folder)}
            with mock.patch("Genesis.run.HubAdapter", return_value=adapter):
                with self.assertRaises(RuntimeError):
                    recover_failed(folder, state, "Synthetic inspection")
            adapter.current.return_value["error_kind"] = "approval_denied"
            with mock.patch("Genesis.run.HubAdapter", return_value=adapter):
                with self.assertRaises(RuntimeError):
                    recover_failed(folder, self.state(folder), "Synthetic inspection")
            adapter.submit.assert_not_called()

    def test_oversized_context_is_not_written_or_submitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state = self.state(folder)
            state.pop("pending")
            adapter = mock.Mock()
            with self.assertRaises(RuntimeError):
                call(folder, state, None, adapter, "C", "x"*65537, True)
            adapter.submit.assert_not_called()
            self.assertEqual(list(folder.iterdir()), [])

    def test_long_context_keeps_original_policy_text_and_approval_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state = self.state(folder)
            state.pop("pending")
            prompt = "x"*5600 + "\nrestricted-action-for-synthetic-test"
            task = {"id": "Tsynthetic", "status": "awaiting_approval", "restricted": ["synthetic policy"]}
            adapter = mock.Mock()
            adapter.submit.return_value = task
            adapter.execute.return_value = task
            with self.assertRaises(RuntimeError):
                call(folder, state, None, adapter, "C", prompt, True)
            self.assertEqual(adapter.submit.call_args.kwargs["policy_text"], prompt)
            self.assertLess(len(adapter.submit.call_args.args[1]), 5500)
            self.assertEqual(state["status"], "awaiting_approval")
            self.assertEqual((folder/".vlens-input-0.txt").read_text(), prompt)

    def test_rejected_full_input_is_not_written_to_agent_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state = self.state(folder)
            state.pop("pending")
            adapter = mock.Mock()
            adapter.validate_policy_text.side_effect = RuntimeError("Synthetic credential policy rejection")
            with self.assertRaises(RuntimeError):
                call(folder, state, None, adapter, "C", "x"*6000, True)
            adapter.submit.assert_not_called()
            self.assertEqual(list(folder.iterdir()), [])

    def test_input_symlink_and_changed_file_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"workspace"
            folder.mkdir()
            outside = root/"outside.txt"
            outside.write_text("must not change")
            (folder/".vlens-input-0.txt").symlink_to(outside)
            with self.assertRaises(OSError):
                save_turn_input(folder, 0, "candidate")
            self.assertEqual(outside.read_text(), "must not change")
            path = save_turn_input(folder, 1, "original")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(save_turn_input(folder, 1, "original"), path)
            with self.assertRaises(RuntimeError):
                save_turn_input(folder, 1, "different")
            self.assertEqual(path.read_text(), "original")

    def test_adapter_preserves_full_input_policy_and_never_approves(self):
        hub = mock.Mock()
        hub.mh = types.SimpleNamespace(SECRET_RE=re.compile("SYNTHETIC_SECRET"))
        hub.classify_restricted.return_value = ["synthetic restricted action"]
        hub.delegate.return_value = ({"id": "Tsynthetic", "status": "awaiting_approval"}, None)
        adapter = HubAdapter.__new__(HubAdapter)
        adapter.hub = hub
        full = "x"*6000 + " restricted operation"
        result = adapter.submit("synthetic", "Read input file", "/test", True, policy_text=full)
        hub.classify_restricted.assert_called_once_with("V-Lens Genesis agent turn", full, "workspace-write")
        self.assertEqual(hub.delegate.call_args.kwargs["force_reasons"], ("synthetic restricted action",))
        self.assertEqual(hub.delegate.call_args.kwargs["max_retries"], 0)
        self.assertTrue(hub.delegate.call_args.kwargs["no_fallback"])
        self.assertEqual(result["status"], "awaiting_approval")
        hub.approve.assert_not_called()
        hub.run_task.assert_not_called()

    def test_adapter_rejects_full_input_secret_and_size_before_delegate(self):
        hub = mock.Mock()
        hub.mh = types.SimpleNamespace(SECRET_RE=re.compile("SYNTHETIC_SECRET"))
        adapter = HubAdapter.__new__(HubAdapter)
        adapter.hub = hub
        with self.assertRaises(RuntimeError):
            adapter.submit("synthetic", "Read input file", "/test", False, policy_text="SYNTHETIC_SECRET")
        with self.assertRaises(ValueError):
            adapter.submit("synthetic", "Read input file", "/test", False, policy_text="x"*65537)
        hub.delegate.assert_not_called()

    def test_export_refuses_room_token_in_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root/"run"
            run.mkdir()
            state = {"room": {"admin_token": "synthetic-admin-token"},
                     "verification_app": {"token": "synthetic-app-token"}, "participants": {},
                     "turns": [], "status": "blocked"}
            (run/"state.json").write_text(json.dumps(state))
            (run/"report.json").write_text(json.dumps({"leak": state["room"]["admin_token"]}))
            with self.assertRaises(ValueError):
                export(run, root/"evidence")
            self.assertFalse((root/"evidence").exists())


if __name__ == "__main__":
    unittest.main()
