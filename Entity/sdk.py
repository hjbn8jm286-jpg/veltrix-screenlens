"""V-Lens Entity SDK (vlens-entity-sdk/0.0.3).

Third-party and first-party apps use this to become independent meeting entities:
register → spawn agent → join Dialogue meeting → claim/execute/verify tasks.
"""
import hashlib
import json
import os
import time
from pathlib import Path

from Dialogue.meeting_engine import DialogueEngine
from . import PROTOCOL_VERSION, SDK_VERSION
from .native_dev import NativeDevRuntime
from .registry import EntityRegistry


class EntitySDKClient:
    def __init__(self, registry_db, meeting_db, entity_id, entity_secret,
                 agent_id, dialogue_token, dialogue_secret, dialogue_nonce,
                 sandbox_dir):
        self.sdk_version = SDK_VERSION
        self.protocol_version = PROTOCOL_VERSION
        self.registry = EntityRegistry(registry_db)
        self.dialogue = DialogueEngine(meeting_db)
        self.entity_id = entity_id
        self.entity_secret = entity_secret
        self.agent_id = agent_id
        self.token = dialogue_token
        self.secret = dialogue_secret
        self.nonce = dialogue_nonce
        self.sandbox = Path(sandbox_dir)
        self.participant_id = None

    def close(self):
        self.dialogue.close()
        self.registry.close()

    def connect(self):
        resp = self.dialogue.authenticate(
            self.token, DialogueEngine.compute_handshake(self.secret, self.nonce)
        )
        self.participant_id = resp["id"]
        self.dialogue.publish_event(
            self.token, "V-Text", "status",
            {
                "event": "entity.sdk.connected",
                "sdk_version": self.sdk_version,
                "entity_id": self.entity_id,
                "agent_id": self.agent_id,
                "pid": os.getpid(),
            },
            f"entity-sdk-{os.getpid()}",
        )
        return resp

    def report_status(self, status_dict):
        return self.dialogue.publish_event(
            self.token, "V-Text", "status",
            {"event": "entity.status", "status": status_dict, "simulated": False},
            f"estatus-{int(time.time()*1000)}",
        )

    def poll(self, limit=50):
        return self.dialogue.pull_incremental_context(self.token, limit=limit)

    def execute_dev_task(self, task_id, relative, content, test_pattern="test_*.py"):
        self.dialogue.depart_for_task(self.token, task_id)
        ent = self.registry.get_entity(self.entity_id)
        dev = NativeDevRuntime(ent["workspace_ref"], self.sandbox)
        result = dev.develop_and_verify(relative, content, test_pattern=test_pattern)
        return self.dialogue.return_with_result(
            self.token, task_id,
            {
                "exit_code": result["exit_code"],
                "sdk_version": self.sdk_version,
                "pid": os.getpid(),
                "simulated": False,
                "argv": result["receipt"]["argv"],
                "output_sha256": result["receipt"]["output_sha256"],
            },
            result["artifact_sha256"],
        )
