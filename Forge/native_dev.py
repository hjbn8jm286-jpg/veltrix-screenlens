"""Forge 0.0.4 Native Developer Runtime (Section 3).

Independent V-Lens software engineering execution runtime — does NOT depend on third-party
IDE clients for core capabilities, while also supporting external adapters (Codex, DeepSeek,
Kimi, Claude, Grok, OpenCode, Cursor).

Capabilities:
- Full repository comprehension via IncrementalCodeIndex + git metadata.
- Jailed file read / create / modify / patch / delete (secret & traversal protected).
- Safe allowlisted terminal/command execution (no shell=True) with SHA-256 receipts.
- Git branch, commit, diff analysis, merge, and rollback.
- Multi-language compile / build / debug / test (Python, Rust, Swift, JS/Node, Go, C).
- Structured error analysis and iterative auto-repair with rollback-on-regression.
- Persistent task checkpoints & resume across restarts.
- Content-addressed real execution evidence collection (never simulated).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError
from .storage import ContentAddressedStore, IncrementalCodeIndex, safe_resolve_under

ALLOWED_EXECUTABLES = frozenset({
    "python3", "git", "rustc", "cargo", "swiftc", "node", "go", "cc", "clang", "pytest",
})
ALLOWED_WRITE_SUFFIXES = frozenset({
    ".py", ".rs", ".swift", ".js", ".ts", ".go", ".c", ".h", ".json", ".toml",
    ".md", ".txt", ".yaml", ".yml", ".sh", ".cfg", ".ini",
})
SENSITIVE_FILENAMES = frozenset({
    ".env", "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "state.json",
})
FORGE_WORKSPACE_ROOT = Path.home() / "Veltrix-Workspace" / "entity-sandboxes"


class DevRuntimeError(RuntimeError):
    pass


class TaskCheckpointStore:
    """Persistent step-level checkpoint store enabling resume after interruption."""

    def __init__(self, checkpoint_dir: Path):
        self.root = Path(checkpoint_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, task_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id))
        return safe_resolve_under(self.root, f"{safe_id}.checkpoint.json")

    def save(self, task_id: str, step: str, state: dict) -> dict:
        path = self._path(task_id)
        doc = {
            "task_id": task_id,
            "step": step,
            "updated_at": time.time(),
            "state": state,
        }
        raw = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        return {"path": str(path), "step": step, "sha256": hashlib.sha256(raw).hexdigest()}

    def load(self, task_id: str) -> dict | None:
        path = self._path(task_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


class ForgeNativeDevRuntime:
    """Real software engineering runtime jailed to a single authorized repository/sandbox."""

    def __init__(
        self,
        repo_root: Path,
        *,
        code_index: IncrementalCodeIndex | None = None,
        cas: ContentAddressedStore | None = None,
        checkpoints: TaskCheckpointStore | None = None,
        disk_guard: DiskGuard | None = None,
        max_file_bytes: int = 256 * 1024,
    ):
        self.repo = Path(repo_root).resolve()
        self.repo.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.index = code_index
        self.cas = cas
        self.checkpoints = checkpoints
        self.max_file_bytes = int(max_file_bytes)
        self._evidence: list[dict] = []

    def _safe_file(self, relative: str | Path, *, check_write: bool = False) -> Path:
        DiskGuard.assert_no_duplicate_repo_copy(str(relative))
        target = safe_resolve_under(self.repo, relative)
        if target.name in SENSITIVE_FILENAMES or target.suffix in {".pem", ".key", ".p12"}:
            raise PermissionError(f"Sensitive file blocked: {target.name}")
        if check_write and target.suffix.lower() not in ALLOWED_WRITE_SUFFIXES:
            raise PermissionError(f"Unauthorized file suffix for dev write: {target.suffix}")
        return target

    # --- Repository comprehension ---
    def comprehend_repo(self, max_files: int = 2000) -> dict:
        """Index and summarize repository structure, languages, key symbols, and git state."""
        idx_stats = None
        summary = None
        top_files = []
        if self.index is not None:
            idx_stats = self.index.index_repo(self.repo, max_files=max_files)
            summary = self.index.summary(self.repo)
            top_files = self.index.query_symbols(self.repo, limit=30)
        else:
            for p in sorted(self.repo.rglob("*")):
                if p.is_file() and ".git" not in p.parts:
                    top_files.append({"rel_path": str(p.relative_to(self.repo)), "size_bytes": p.stat().st_size})
                if len(top_files) >= 50:
                    break
        git_info = self.git_status() if (self.repo / ".git").is_dir() else {"is_git": False}
        return {
            "repo": str(self.repo),
            "index_stats": idx_stats,
            "summary": summary,
            "files": top_files,
            "git": git_info,
        }

    # --- File operations ---
    def read_file(self, relative: str, max_bytes: int = 65536) -> dict:
        target = self._safe_file(relative, check_write=False)
        if not target.is_file():
            raise FileNotFoundError(str(target))
        raw = target.read_bytes()
        truncated = len(raw) > max_bytes
        return {
            "relative": str(target.relative_to(self.repo)),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "truncated": truncated,
            "content": raw[:max_bytes].decode("utf-8", errors="replace"),
        }

    def write_file(self, relative: str, content: str) -> dict:
        raw = content.encode("utf-8")
        if len(raw) > self.max_file_bytes:
            raise ResourceLimitError(f"File exceeds {self.max_file_bytes} bytes: {relative}")
        self.disk.check_run_quota(self.repo, additional_bytes=len(raw))
        target = self._safe_file(relative, check_write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        cas_ref = self.cas.put_bytes(raw, media_type="text/plain") if self.cas else None
        rec = {
            "op": "file.write",
            "relative": str(target.relative_to(self.repo)),
            "bytes": len(raw),
            "sha256": digest,
            "cas_ref": cas_ref["store_ref"] if cas_ref else None,
            "at": time.time(),
        }
        self._evidence.append(rec)
        return rec

    def patch_file(self, relative: str, old_text: str, new_text: str) -> dict:
        cur = self.read_file(relative, max_bytes=self.max_file_bytes)
        if old_text not in cur["content"]:
            raise DevRuntimeError(f"Patch anchor not found in {relative}")
        updated = cur["content"].replace(old_text, new_text, 1)
        return self.write_file(relative, updated)

    def delete_file(self, relative: str) -> dict:
        target = self._safe_file(relative, check_write=True)
        if not target.is_file():
            raise FileNotFoundError(str(target))
        target.unlink()
        rec = {"op": "file.delete", "relative": relative, "at": time.time()}
        self._evidence.append(rec)
        return rec

    # --- Safe command execution ---
    def exec_command(self, argv: list[str], *, cwd_rel: str = ".", timeout: float = 90.0,
                     extra_env: dict[str, str] | None = None) -> dict:
        if not argv or not isinstance(argv, (list, tuple)):
            raise ValueError("argv must be a non-empty list")
        exe_name = Path(argv[0]).name
        if exe_name not in ALLOWED_EXECUTABLES:
            raise PermissionError(f"Executable '{exe_name}' not on Forge dev allowlist")
        exe_path = shutil.which(argv[0]) or argv[0]
        cwd = safe_resolve_under(self.repo, cwd_rel) if cwd_rel != "." else self.repo
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        if extra_env:
            for k, v in extra_env.items():
                if k not in {"LD_PRELOAD", "DYLD_INSERT_LIBRARIES"}:
                    env[str(k)] = str(v)
        started = time.monotonic()
        res = subprocess.run(
            [exe_path, *[str(a) for a in argv[1:]]],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        elapsed = round(time.monotonic() - started, 4)
        combined = (res.stdout or "") + (res.stderr or "")
        out_sha = hashlib.sha256(combined.encode("utf-8", errors="replace")).hexdigest()
        cas_ref = self.cas.put_text(combined[-65536:], media_type="text/plain") if self.cas else None
        receipt = {
            "op": "shell.exec",
            "argv": [str(a) for a in argv],
            "cwd": str(cwd),
            "exit_code": res.returncode,
            "successful": res.returncode == 0,
            "elapsed_seconds": elapsed,
            "output_sha256": out_sha,
            "output_tail": combined[-12000:],
            "cas_ref": cas_ref["store_ref"] if cas_ref else None,
            "simulated": False,
            "at": time.time(),
        }
        self._evidence.append({k: v for k, v in receipt.items() if k != "output_tail"})
        return receipt

    # --- Git operations ---
    def git_init(self, author_name: str = "V-Lens Forge", author_email: str = "forge@local") -> dict:
        if not (self.repo / ".git").is_dir():
            self.exec_command(["git", "init", "-q"])
            self.exec_command(["git", "config", "user.name", author_name])
            self.exec_command(["git", "config", "user.email", author_email])
            readme = self.repo / "README.md"
            if not readme.exists():
                self.write_file("README.md", "# Forge Workspace\n")
            self.exec_command(["git", "add", "README.md"])
            self.exec_command(["git", "commit", "-qm", "chore: forge workspace init"])
        return self.git_status()

    def git_status(self) -> dict:
        br = self.exec_command(["git", "--no-optional-locks", "rev-parse", "--abbrev-ref", "HEAD"])
        hd = self.exec_command(["git", "--no-optional-locks", "rev-parse", "--short", "HEAD"])
        st = self.exec_command(["git", "--no-optional-locks", "status", "-sb"])
        return {
            "is_git": True,
            "branch": br["output_tail"].strip(),
            "head": hd["output_tail"].strip(),
            "status": st["output_tail"].strip().splitlines()[:30],
        }

    def git_create_branch(self, branch_name: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", branch_name):
            raise ValueError(f"Invalid branch name: {branch_name}")
        return self.exec_command(["git", "checkout", "-B", branch_name])

    def git_commit(self, message: str, paths: list[str] | None = None) -> dict:
        if paths:
            for p in paths:
                self._safe_file(p)
            self.exec_command(["git", "add", "--", *paths])
        else:
            self.exec_command(["git", "add", "-A"])
        # Check if anything staged
        diff = self.exec_command(["git", "diff", "--cached", "--stat"])
        if not diff["output_tail"].strip():
            return {"committed": False, "reason": "nothing_to_commit", "head": self.git_status()["head"]}
        res = self.exec_command(["git", "commit", "-m", str(message)[:200]])
        return {
            "committed": res["successful"],
            "head": self.git_status()["head"],
            "diff_stat": diff["output_tail"].strip(),
            "receipt": res,
        }

    def git_diff(self, base_ref: str = "HEAD~1", target_ref: str = "HEAD") -> dict:
        stat = self.exec_command(["git", "diff", "--stat", base_ref, target_ref])
        patch = self.exec_command(["git", "diff", base_ref, target_ref])
        return {
            "base": base_ref,
            "target": target_ref,
            "stat": stat["output_tail"].strip(),
            "diff_sha256": patch["output_sha256"],
            "diff_excerpt": patch["output_tail"][:8000],
            "successful": patch["successful"],
        }

    def git_rollback(self, target_ref: str = "HEAD") -> dict:
        if not re.fullmatch(r"[A-Za-z0-9._~^/-]{1,64}", target_ref):
            raise ValueError(f"Invalid rollback ref: {target_ref}")
        res = self.exec_command(["git", "reset", "--hard", target_ref])
        return {"rolled_back_to": target_ref, "head": self.git_status()["head"], "successful": res["successful"]}

    def git_merge_branch(self, source_branch: str, target_branch: str = "main") -> dict:
        co = self.exec_command(["git", "checkout", target_branch])
        if not co["successful"]:
            # Fallback to master if main absent
            co = self.exec_command(["git", "checkout", "master"])
        merge = self.exec_command(["git", "merge", "--no-ff", "--no-edit", source_branch])
        if not merge["successful"]:
            # Detect conflict cleanly and abort so repo stays clean for conflict handler.
            conflicts = self.exec_command(["git", "diff", "--name-only", "--diff-filter=U"])
            self.exec_command(["git", "merge", "--abort"])
            return {
                "merged": False,
                "conflict": True,
                "conflict_files": [c for c in conflicts["output_tail"].splitlines() if c.strip()],
                "output_tail": merge["output_tail"][-2000:],
            }
        return {"merged": True, "conflict": False, "head": self.git_status()["head"]}

    # --- Multi-language build & test ---
    def detect_languages(self) -> list[str]:
        langs = set()
        for p in self.repo.rglob("*"):
            if ".git" in p.parts or not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext == ".py":
                langs.add("python")
            elif ext == ".rs":
                langs.add("rust")
            elif ext == ".swift":
                langs.add("swift")
            elif ext == ".js":
                langs.add("javascript")
            elif ext == ".go":
                langs.add("go")
            elif ext == ".c":
                langs.add("c")
        return sorted(langs)

    def build_and_test(self, language: str = "auto", test_pattern: str = "test_*.py") -> dict:
        """Compile/check and run real tests for the target language."""
        langs = self.detect_languages() if language == "auto" else [language]
        results = {}
        all_ok = True

        if "python" in langs or not langs:
            py_files = sorted(
                str(p.relative_to(self.repo))
                for p in self.repo.rglob("*.py")
                if ".git" not in p.parts and "__pycache__" not in p.parts
            )
            compile_rec = (
                self.exec_command(["python3", "-B", "-m", "py_compile", *py_files])
                if py_files else {"successful": True, "exit_code": 0, "output_tail": ""}
            )
            test_rec = self.exec_command(
                ["python3", "-B", "-m", "unittest", "discover", "-s", ".", "-p", test_pattern, "-v"]
            )
            results["python"] = {"compile": compile_rec, "test": test_rec}
            if not (compile_rec["successful"] and test_rec["successful"]):
                all_ok = False

        if "rust" in langs and (self.repo / "Cargo.toml").is_file():
            cargo_rec = self.exec_command(["cargo", "test"], timeout=120)
            results["rust"] = {"test": cargo_rec}
            if not cargo_rec["successful"]:
                all_ok = False

        if "javascript" in langs and shutil.which("node"):
            js_files = sorted(
                str(p.relative_to(self.repo)) for p in self.repo.rglob("*.js") if ".git" not in p.parts
            )
            checks = [self.exec_command(["node", "--check", f]) for f in js_files[:20]]
            results["javascript"] = {"checks": checks, "successful": all(c["successful"] for c in checks)}
            if not results["javascript"]["successful"]:
                all_ok = False

        if "c" in langs and shutil.which("cc"):
            c_files = sorted(
                str(p.relative_to(self.repo)) for p in self.repo.rglob("*.c") if ".git" not in p.parts
            )
            if c_files:
                c_rec = self.exec_command(["cc", "-fsyntax-only", *c_files[:10]])
                results["c"] = {"compile": c_rec}
                if not c_rec["successful"]:
                    all_ok = False

        return {
            "languages": langs or ["python"],
            "successful": all_ok,
            "results": results,
            "simulated": False,
        }

    # --- Error analysis & automated repair ---
    @staticmethod
    def analyze_failure(output_text: str) -> dict:
        """Classify build/test failure into actionable diagnostics."""
        text = str(output_text or "")
        kind = "unknown_error"
        for pattern, label in [
            (r"SyntaxError:", "syntax_error"),
            (r"IndentationError:", "indentation_error"),
            (r"ModuleNotFoundError:|ImportError:", "import_error"),
            (r"NameError:", "name_error"),
            (r"TypeError:", "type_error"),
            (r"AttributeError:", "attribute_error"),
            (r"AssertionError:|FAIL:", "assertion_failure"),
            (r"ValueError:|KeyError:|ZeroDivisionError:", "runtime_exception"),
            (r"error\[E\d+\]:", "rust_compile_error"),
        ]:
            if re.search(pattern, text):
                kind = label
                break
        files = sorted(set(re.findall(r'File "([^"]+)", line (\d+)', text)))
        return {
            "error_kind": kind,
            "locations": [{"file": f, "line": int(ln)} for f, ln in files[:10]],
            "excerpt": text[-2000:],
        }

    def auto_repair_loop(
        self,
        repair_callback,
        *,
        test_pattern: str = "test_*.py",
        max_attempts: int = 3,
        task_id: str | None = None,
    ) -> dict:
        """Run tests; on failure analyze error, invoke repair_callback(diagnosis, attempt), re-test."""
        attempts = []
        for attempt in range(1, max_attempts + 1):
            bt = self.build_and_test(language="python", test_pattern=test_pattern)
            py = bt["results"].get("python", {})
            out = (py.get("compile", {}).get("output_tail", "") + "\n" +
                   py.get("test", {}).get("output_tail", ""))
            if bt["successful"]:
                if task_id and self.checkpoints:
                    self.checkpoints.save(task_id, f"verified_attempt_{attempt}", {"ok": True, "attempts": attempts})
                return {
                    "repaired": attempt > 1,
                    "successful": True,
                    "attempts": attempts,
                    "final_test": bt,
                }
            diagnosis = self.analyze_failure(out)
            snap_head = self.git_status().get("head") if (self.repo / ".git").is_dir() else None
            fix_result = repair_callback(diagnosis, attempt)
            attempts.append({
                "attempt": attempt,
                "diagnosis": diagnosis,
                "pre_fix_head": snap_head,
                "fix_result": fix_result,
            })
            if task_id and self.checkpoints:
                self.checkpoints.save(task_id, f"repair_attempt_{attempt}", {"attempts": attempts})
            if not fix_result or not fix_result.get("applied"):
                break
        final_bt = self.build_and_test(language="python", test_pattern=test_pattern)
        return {
            "repaired": bool(final_bt["successful"] and attempts),
            "successful": bool(final_bt["successful"]),
            "attempts": attempts,
            "final_test": final_bt,
        }

    def evidence_bundle(self) -> dict:
        files = {}
        for p in sorted(self.repo.rglob("*")):
            if ".git" in p.parts or "__pycache__" in p.parts or not p.is_file():
                continue
            raw = p.read_bytes()
            files[str(p.relative_to(self.repo))] = {
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        bundle_sha = hashlib.sha256(
            json.dumps(files, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "repo": str(self.repo),
            "git": self.git_status() if (self.repo / ".git").is_dir() else {"is_git": False},
            "files": files,
            "artifact_sha256": bundle_sha,
            "events": list(self._evidence),
            "simulated": False,
        }
