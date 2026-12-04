"""Independent V-Lens Developer Agent Runner + External Agent Bridge (Section 3).

1) VLensNativeAgentRunner:
   - V-Lens's OWN independent agent execution engine (does NOT depend on Codex/Claude/Kimi).
   - Uses local Ollama LLM (e.g. gpt-oss-20b:latest) directly over HTTP to generate
     architecture plans, source files, unit tests, plugins, error fixes, and security audits,
     then executes them directly through ForgeNativeDevRuntime with real file/git/test receipts.
2) ExternalCollabAgentRunner:
   - Bridges legal external developer agents (Codex, DeepSeek, Kimi, Claude, Grok, OpenCode)
     via ~/Veltrix-Workspace/runtime/collab.py in write-authorized git sandboxes.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

from Entity.remote_collab import RemoteCollabRuntime, ensure_git_sandbox
from .native_dev import ForgeNativeDevRuntime
from .storage import ResourceBudgetManager


def _extract_json_object(text: str) -> dict | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    # Direct parse first.
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Strip markdown fences if present.
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    # Fallback balanced braces.
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(raw[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


class VLensNativeAgentRunner:
    """Independent V-Lens local LLM + ForgeNativeDevRuntime execution loop."""

    def __init__(
        self,
        *,
        ollama_url: str = "http://127.0.0.1:11434",
        model: str = "gpt-oss-20b:latest",
        budget_manager: ResourceBudgetManager | None = None,
    ):
        self.ollama_url = ollama_url.rstrip("/")
        self.model = model
        self.budgets = budget_manager
        self._ollama_lock = threading.Lock()

    def call_llm(self, agent_id: str, system_prompt: str, user_prompt: str, *,
                 expect_json: bool = True, max_tokens: int = 2048, timeout: float = 180.0) -> dict:
        started = time.monotonic()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "options": {"num_predict": int(max_tokens), "temperature": 0.1},
        }
        model_l = self.model.lower()
        if "gpt-oss" in model_l:
            # gpt-oss uses Harmony reasoning levels ("low"/"medium"/"high"); "low" cuts latency ~4x.
            payload["think"] = "low"
        elif any(tag in model_l for tag in ("qwen3", "deepseek-r1", "qwq")):
            payload["think"] = False
        if expect_json:
            payload["format"] = "json"
        parsed_url = urllib.parse.urlparse(self.ollama_url)
        if parsed_url.scheme != "http" or parsed_url.hostname not in {"127.0.0.1", "localhost"}:
            raise PermissionError("VLensNativeAgentRunner only allows loopback Ollama http://127.0.0.1")
        port = int(parsed_url.port or 11434)
        with self._ollama_lock:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            try:
                conn.request(
                    "POST",
                    "/api/chat",
                    body=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                raw_body = resp.read().decode("utf-8")
                if resp.status != 200:
                    raise RuntimeError(f"Ollama HTTP {resp.status}: {raw_body[:400]}")
                data = json.loads(raw_body)
            finally:
                conn.close()
        elapsed = round(time.monotonic() - started, 4)
        content = (data.get("message") or {}).get("content") or ""
        prompt_toks = int(data.get("prompt_eval_count") or len(user_prompt) // 4)
        comp_toks = int(data.get("eval_count") or len(content) // 4)
        total_toks = max(1, prompt_toks + comp_toks)
        if self.budgets is not None:
            self.budgets.consume(agent_id, tokens=total_toks, remote_calls=0, cpu_seconds=elapsed)
        parsed = _extract_json_object(content) if expect_json else None
        return {
            "ok": bool(content.strip()) and (not expect_json or parsed is not None),
            "model": self.model,
            "provider": "vlens-native-ollama",
            "content": content,
            "parsed": parsed,
            "tokens": total_toks,
            "elapsed_seconds": elapsed,
            "simulated": False,
        }

    def execute_coding_task(
        self,
        agent_id: str,
        runtime: ForgeNativeDevRuntime,
        objective: str,
        *,
        test_pattern: str = "test_*.py",
        branch_name: str | None = None,
        max_repair_attempts: int = 2,
        task_id: str | None = None,
    ) -> dict:
        """Autonomously comprehend repo, generate files via local LLM, test, and auto-repair."""
        repo_ctx = runtime.comprehend_repo()
        if branch_name and (runtime.repo / ".git").is_dir():
            runtime.git_create_branch(branch_name)

        sys_prompt = (
            "You are an independent V-Lens Native software engineering agent. "
            "Reply ONLY with a valid JSON object matching:\n"
            '{"plan": "short summary", "files": {"relative/path.py": "full file content"}, '
            '"commit_message": "feat: ..."}.\n'
            "Use Python standard library only. Never include markdown outside JSON."
        )
        existing_snippets = {}
        for f in (repo_ctx.get("files") or [])[:8]:
            rel = f.get("rel_path")
            if rel and rel.endswith((".py", ".md", ".json")):
                try:
                    existing_snippets[rel] = runtime.read_file(rel, max_bytes=4096)["content"]
                except Exception:
                    pass
        user_prompt = (
            f"Objective:\n{objective}\n\n"
            f"Existing repository files:\n{json.dumps(existing_snippets, ensure_ascii=False)}\n"
            "Write complete, clean, runnable files and unit tests."
        )
        llm_resp = self.call_llm(agent_id, sys_prompt, user_prompt, expect_json=True, max_tokens=4096)
        if not llm_resp["ok"] or not isinstance((llm_resp["parsed"] or {}).get("files"), dict):
            llm_resp = self.call_llm(
                agent_id,
                sys_prompt,
                user_prompt + "\nKeep code concise (<120 lines per file) so the JSON closes cleanly.",
                expect_json=True,
                max_tokens=4096,
            )
        if not llm_resp["ok"] or not isinstance((llm_resp["parsed"] or {}).get("files"), dict):
            return {
                "ok": False,
                "error": "vlens_native_llm_invalid_output",
                "llm": {k: v for k, v in llm_resp.items() if k != "content"},
                "raw_tail": llm_resp.get("content", "")[-1000:],
                "simulated": False,
            }

        written = []
        for rel, content in llm_resp["parsed"]["files"].items():
            if isinstance(content, str) and Path(rel).suffix:
                written.append(runtime.write_file(rel, content))

        def _repair(diagnosis: dict, attempt: int) -> dict:
            cur_files = {}
            for w in written:
                try:
                    cur_files[w["relative"]] = runtime.read_file(w["relative"], max_bytes=8192)["content"]
                except Exception:
                    pass
            fix_prompt = (
                f"Tests failed (attempt {attempt}). Diagnosis:\n"
                f"{json.dumps(diagnosis, ensure_ascii=False)}\n\n"
                f"Current files:\n{json.dumps(cur_files, ensure_ascii=False)}\n\n"
                "Return JSON {\"analysis\": \"...\", \"files\": {\"path.py\": \"full fixed content\"}} "
                "fixing the root cause without weakening assertions."
            )
            fix_resp = self.call_llm(agent_id, sys_prompt, fix_prompt, expect_json=True, max_tokens=2400)
            if not fix_resp["ok"] or not isinstance((fix_resp["parsed"] or {}).get("files"), dict):
                return {"applied": False, "error": "repair_llm_invalid"}
            patched = []
            for rel, content in fix_resp["parsed"]["files"].items():
                if isinstance(content, str):
                    patched.append(runtime.write_file(rel, content))
            return {"applied": bool(patched), "patched": [p["relative"] for p in patched],
                    "analysis": fix_resp["parsed"].get("analysis", "")}

        loop = runtime.auto_repair_loop(
            _repair, test_pattern=test_pattern, max_attempts=max_repair_attempts, task_id=task_id
        )
        commit_info = None
        if loop["successful"] and (runtime.repo / ".git").is_dir():
            msg = str(llm_resp["parsed"].get("commit_message") or f"feat: forge native task {task_id or ''}").strip()
            commit_info = runtime.git_commit(msg)
        return {
            "ok": bool(loop["successful"]),
            "backend": "vlens-native",
            "model": self.model,
            "plan": llm_resp["parsed"].get("plan", ""),
            "written_files": [w["relative"] for w in written],
            "repair_loop": loop,
            "commit": commit_info,
            "evidence": runtime.evidence_bundle(),
            "simulated": False,
        }


class ExternalCollabAgentRunner:
    """Bridge for external headless dev agents (codex, deepseek, kimi, claude, grok, opencode)."""

    def __init__(self, *, disk_guard=None, budget_manager: ResourceBudgetManager | None = None):
        self.remote = RemoteCollabRuntime(disk_guard=disk_guard, auto_approve_entity=True)
        self.budgets = budget_manager

    def run_turn(
        self,
        agent_id: str,
        adapter: str,
        objective: str,
        sandbox_dir: Path,
        *,
        writable: bool = True,
        title: str | None = None,
        timeout: int = 240,
        merge: bool = True,
    ) -> dict:
        project = ensure_git_sandbox(sandbox_dir, disk_guard=self.remote.disk)
        started = time.monotonic()
        res = self.remote.run_turn(
            adapter, objective, project, writable=writable, title=title, timeout=timeout, merge=merge
        )
        elapsed = round(time.monotonic() - started, 4)
        est_tokens = max(500, (len(objective) + len(res.get("result") or "")) // 3)
        if self.budgets is not None:
            self.budgets.consume(agent_id, tokens=est_tokens, remote_calls=1, cpu_seconds=elapsed)
        res["elapsed_seconds"] = elapsed
        res["estimated_tokens"] = est_tokens
        return res
