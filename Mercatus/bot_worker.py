"""REAL Independent Subprocess Bot Runtime (local bot market Chapters 3, 7, 10, 16).

Each hired Market Bot runs as its OWN isolated OS process (`subprocess.Popen`) with:
- Its own distinct OS PID (`os.getpid()`).
- Its own isolated workspace directory and private conversation context history.
- Its own real local Ollama (`http://127.0.0.1:11434/api/generate`) model inference calls
  returning REAL `prompt_eval_count` & `eval_count` token counts and real CPU/RSS metrics.
- Zero single-model roleplay impersonation across bots.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def _call_local_ollama(model: str, prompt: str, *, num_predict: int = 48, timeout: int = 30) -> dict[str, Any]:
    """Call real local Ollama server (ECONOMY.md L1 local-first) and return exact token telemetry."""
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"num_predict": num_predict, "temperature": 0.2},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    wall_ms = max(1, int((time.perf_counter() - t0) * 1000))
    text = (raw.get("response") or "").strip()
    thinking = (raw.get("thinking") or "").strip()
    if not text and thinking:
        text = thinking[:240]
    in_tok = int(raw.get("prompt_eval_count") or 0)
    out_tok = int(raw.get("eval_count") or 0)
    if not text or in_tok <= 0 or out_tok <= 0:
        raise ValueError("incomplete Ollama response or missing token counts")
    # Reasoning tokens estimated from thinking segment only when model emitted thinking
    reason_tok = max(0, len(thinking.split())) if thinking else 0
    return {
        "model": model,
        "vendor": "local-ollama",
        "text": text,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cached_tokens": 0,
        "reasoning_tokens": reason_tok,
        "wall_ms": wall_ms,
        "real_local_model": True,
    }


def _execute_local_sandbox_task(workspace: Path, task_id: str, instruction: str, data: dict[str, Any]) -> dict[str, Any]:
    """Execute a real, verifiable local task inside this Bot's isolated workspace directory."""
    artifact_path = workspace / f"task_{task_id}.json"
    result_body: dict[str, Any] = {
        "task_id": task_id,
        "worker_pid": os.getpid(),
        "instruction": instruction,
        "workspace": str(workspace),
        "computed": {},
    }
    kind = data.get("task_kind", "audit_checksum")
    if kind == "audit_checksum":
        items = data.get("items", [])
        digests = {str(k): hashlib.sha256(str(v).encode("utf-8")).hexdigest() for k, v in items}
        result_body["computed"] = {"verified_count": len(digests), "digests": digests}
    elif kind == "budget_forecast":
        rates = [int(x) for x in data.get("unit_costs", [10, 20, 30])]
        result_body["computed"] = {
            "total_units": sum(rates),
            "max_unit": max(rates) if rates else 0,
            "count": len(rates),
        }
    elif kind == "policy_check":
        rules = list(data.get("rules", []))
        violations = [r for r in rules if "aurum" in str(r).lower() or "sk-" in str(r).lower()]
        result_body["computed"] = {
            "rules_checked": len(rules),
            "violations": violations,
            "compliant": len(violations) == 0,
        }
    else:
        result_body["computed"] = {"echo_keys": sorted(data.keys())}

    raw = json.dumps(result_body, sort_keys=True, indent=2).encode("utf-8")
    artifact_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    return {
        "artifact_path": str(artifact_path),
        "artifact_sha256": sha,
        "bytes_written": len(raw),
        "computed": result_body["computed"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-id", required=True)
    ap.add_argument("--role", required=True)
    ap.add_argument("--model", default="gpt-oss-20b:latest")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--funding", required=True)
    args = ap.parse_args()

    ws = Path(args.workspace).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    context_history: list[dict[str, Any]] = []
    checkpoint_path = ws / "checkpoint.json"
    halted_due_to_budget = False

    def emit(obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    # Announce independent process readiness with distinct OS PID & isolated workspace
    emit(
        {
            "event": "ready",
            "agent_id": args.agent_id,
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "workspace": str(ws),
            "model": args.model,
            "funding": args.funding,
        }
    )

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        cmd = json.loads(line)
        op = cmd.get("op")
        if op == "shutdown":
            emit({"ok": True, "op": "shutdown", "agent_id": args.agent_id, "pid": os.getpid()})
            break
        elif op == "halt_budget_exhausted":
            halted_due_to_budget = True
            cp = {
                "agent_id": args.agent_id,
                "pid": os.getpid(),
                "reason": "budget_exhausted",
                "saved_context_turns": len(context_history),
                "saved_at": time.time(),
            }
            checkpoint_path.write_text(json.dumps(cp, indent=2), encoding="utf-8")
            emit(
                {
                    "ok": True,
                    "op": "halt_budget_exhausted",
                    "agent_id": args.agent_id,
                    "pid": os.getpid(),
                    "checkpoint_path": str(checkpoint_path),
                    "inference_stopped": True,
                }
            )
        elif op == "infer":
            if halted_due_to_budget:
                emit(
                    {
                        "ok": False,
                        "error": "budget_exhausted_inference_stopped",
                        "agent_id": args.agent_id,
                        "pid": os.getpid(),
                    }
                )
                continue
            r0 = resource.getrusage(resource.RUSAGE_SELF)
            prompt = str(cmd.get("prompt", ""))
            use_ollama = bool(cmd.get("use_ollama", True))
            full_prompt = (
                f"You are independent VOS Market Bot `{args.agent_id}` (role: {args.role}, PID {os.getpid()}). "
                f"Reply concisely in 1-2 sentences to this V-Lens meeting prompt: {prompt}"
            )
            try:
                if use_ollama:
                    inf = _call_local_ollama(args.model, full_prompt, num_predict=48)
                else:
                    raise urllib.error.URLError("ollama_disabled_by_caller")
            except Exception as exc:
                emit({"ok": False, "error": f"ollama_error:{exc}", "agent_id": args.agent_id, "pid": os.getpid()})
                continue
            r1 = resource.getrusage(resource.RUSAGE_SELF)
            cpu_ms = max(1, int(((r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)) * 1000))
            rss_mb = max(1, int(r1.ru_maxrss // (1024 * 1024)))  # macOS ru_maxrss is in bytes
            context_history.append({"prompt": prompt, "reply": inf["text"], "ts": time.time()})
            emit(
                {
                    "ok": True,
                    "op": "infer",
                    "agent_id": args.agent_id,
                    "pid": os.getpid(),
                    "context_turns": len(context_history),
                    "reply": inf["text"],
                    "metrics": {
                        "vendor": inf["vendor"],
                        "model": inf["model"],
                        "input_tokens": inf["input_tokens"],
                        "output_tokens": inf["output_tokens"],
                        "cached_tokens": inf["cached_tokens"],
                        "reasoning_tokens": inf["reasoning_tokens"],
                        "cpu_ms": cpu_ms,
                        "wall_ms": inf["wall_ms"],
                        "mem_mb_s": max(1, rss_mb),
                        "real_local_model": inf["real_local_model"],
                    },
                }
            )
        elif op == "run_task":
            if halted_due_to_budget:
                emit({"ok": False, "error": "budget_exhausted_inference_stopped", "agent_id": args.agent_id, "pid": os.getpid()})
                continue
            r0 = resource.getrusage(resource.RUSAGE_SELF)
            task_id = str(cmd.get("task_id", "t1"))
            instruction = str(cmd.get("instruction", ""))
            data = dict(cmd.get("data") or {})
            out = _execute_local_sandbox_task(ws, task_id, instruction, data)
            r1 = resource.getrusage(resource.RUSAGE_SELF)
            cpu_ms = max(1, int(((r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)) * 1000))
            context_history.append({"task_id": task_id, "sha256": out["artifact_sha256"]})
            emit(
                {
                    "ok": True,
                    "op": "run_task",
                    "agent_id": args.agent_id,
                    "pid": os.getpid(),
                    "task_id": task_id,
                    "artifact": out,
                    "cpu_ms": cpu_ms,
                }
            )
        else:
            emit({"ok": False, "error": f"unknown_op:{op}", "agent_id": args.agent_id})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
