"""Versioned V-Lens SDK (vlens-sdk/0.0.2) for external applications & VOS companion services.

Allows an external process to:
1. Register an independent `application` principal (never masquerading as an Agent).
2. Authenticate via HMAC-SHA256 challenge-response handshake.
3. Accept room invitations, pull incremental events, publish discussion/data refs,
   depart to execute assigned tasks, and return verifiable execution receipts.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import PROTOCOL_VERSION, SDK_VERSION
from .meeting_engine import DialogueEngine


class VLensAppClient:
    """In-process or child-process SDK client bound to a DialogueEngine database."""

    def __init__(self, db_path, app_name, app_version, token, secret, challenge_nonce):
        self.sdk_version = SDK_VERSION
        self.protocol_version = PROTOCOL_VERSION
        self.app_name = app_name
        self.app_version = app_version
        self.token = token
        self.secret = secret
        self.challenge_nonce = challenge_nonce
        self.engine = DialogueEngine(db_path)
        self.participant_id = None

    def close(self):
        self.engine.close()

    def connect(self):
        response = DialogueEngine.compute_handshake(self.secret, self.challenge_nonce)
        res = self.engine.authenticate(self.token, response)
        self.participant_id = res["id"]
        self.engine.publish_event(
            self.token,
            "V-Text",
            "status",
            {
                "event": "application.connected",
                "sdk_version": self.sdk_version,
                "app_name": self.app_name,
                "app_version": self.app_version,
                "pid": os.getpid(),
            },
            f"sdk-conn-{os.getpid()}",
        )
        return res

    def heartbeat(self):
        return self.engine.heartbeat(self.token)

    def poll_events(self, limit=50):
        return self.engine.pull_incremental_context(self.token, limit=limit)

    def post_message(self, text, topic="application", request_id=None):
        return self.engine.publish_event(
            self.token,
            "V-Text",
            "discussion",
            {"text": text, "topic": topic, "sdk_version": self.sdk_version, "pid": os.getpid()},
            request_id or f"sdk-msg-{int(time.time()*1000)}",
        )

    def execute_assigned_task(self, task_id, work_fn):
        self.engine.depart_for_task(self.token, task_id)
        started = time.monotonic()
        output = work_fn()
        elapsed = round(time.monotonic() - started, 4)
        encoded = json.dumps(output, ensure_ascii=False, sort_keys=True).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        receipt = {
            "sdk_version": self.sdk_version,
            "app_name": self.app_name,
            "app_version": self.app_version,
            "pid": os.getpid(),
            "exit_code": 0,
            "elapsed_seconds": elapsed,
            "output_summary": output,
            "attestation": "independent OS process; same-user trust boundary",
        }
        return self.engine.return_with_result(self.token, task_id, receipt, digest)


def launch_independent_app_process(module_name, payload, cwd, timeout=20):
    """Spawn a real separate OS process speaking vlens-sdk/0.0.2 over stdin/stdout pipe."""
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", module_name],
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    raw_in = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        out, err = proc.communicate(raw_in, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError("Independent SDK application timed out")
    if proc.returncode != 0:
        raise RuntimeError(f"SDK application failed (rc={proc.returncode}): {err.decode('utf-8', 'replace')[-1000:]}")
    return json.loads(out.decode("utf-8"))
