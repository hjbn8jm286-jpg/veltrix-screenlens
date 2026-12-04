"""Sample real independent application participant using vlens-sdk/0.0.2.

Runs as a separate OS process, authenticates via challenge-response, inspects an
authorized project root read-only, posts a status message, executes its assigned
V-Action task, and submits a SHA-256 bound receipt.
"""
import json
import os
import sys

from .agent_runtime import ProjectStatusReader
from .sdk import VLensAppClient


def main():
    req = json.loads(sys.stdin.buffer.read(65536).decode("utf-8"))
    client = VLensAppClient(
        db_path=req["db_path"],
        app_name="vlens.repo-inspector",
        app_version="0.0.2",
        token=req["token"],
        secret=req["secret"],
        challenge_nonce=req["challenge_nonce"],
    )
    try:
        auth = client.connect()
        reader = ProjectStatusReader([req["repo_path"]])
        summary = reader.git_summary(req["repo_path"])
        client.post_message(
            f"Repo inspector online (pid={os.getpid()}): branch={summary['branch']} head={summary['head']}",
            topic="project-status",
            request_id=f"app-hi-{req['task_id']}",
        )
        ev = client.execute_assigned_task(req["task_id"], lambda: summary)
        client.heartbeat()
        print(json.dumps({
            "ok": True,
            "pid": os.getpid(),
            "participant_id": auth["id"],
            "task_event_seq": ev["seq"],
            "artifact_sha256": ev["body"]["artifact_sha256"],
            "summary": summary,
        }, ensure_ascii=False))
    finally:
        client.close()


if __name__ == "__main__":
    main()
