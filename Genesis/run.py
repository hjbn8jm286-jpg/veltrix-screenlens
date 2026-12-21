"""Genesis 0.0.1 real-agent meeting driver. No model responses are built into this file.

python3 -m Genesis.run start --run-dir .genesis-runs/<new-name>
python3 -m Genesis.run resume --run-dir .genesis-runs/<same-name>
python3 -m Genesis.run stop --run-dir .genesis-runs/<same-name>

Agent turns reuse existing Veltrix policy, native sessions, worktrees and executor.
Approval waits persist. A failed or interrupted turn is never silently replayed.
"""
import argparse
import difflib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from .hub_adapter import HubAdapter
from .protocol import RoomLedger

MAX_TURNS = 10
MAX_FILES = 24
MAX_FILE_BYTES = 65536
MAX_SNAPSHOT_BYTES = 524288
MAX_LOG_BYTES = 262144
SHADOW_MODULES = frozenset({"unittest", "json", "sys", "os", "pathlib", "importlib",
                            "site", "sitecustomize", "usercustomize", "traceback", "io",
                            "types", "inspect", "collections", "functools", "logging"})
WORKSPACE_INSTRUCTIONS = (
    "This is a delegated V-Lens test task, not the original project. Do not orchestrate VMs or delegate further. "
    "Only operate in this workspace. Use Python standard library. No network, package installs or credentials. "
    "Keep artifacts below 24 files / 512 KiB. Run tests with PYTHONDONTWRITEBYTECODE=1.\n")


def save(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode()
    if len(data) > 2_000_000:
        raise RuntimeError("State quota exceeded")
    temp = path.with_suffix(".tmp")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)
    os.replace(temp, path)


def result_json(text):
    # Require one explicit structured answer, not a guessed success from natural language.
    matches = list(re.finditer(r"^RESULT:\s*", text, flags=re.M))
    if not matches:
        raise ValueError("No structured RESULT")
    raw = text[matches[-1].end():].strip()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("RESULT must be an object")
    return value


def snapshot(folder):
    result, total = {}, 0
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError("Symlink artifact rejected")
        if not path.is_file():
            continue
        if path.suffix not in {".py", ".md", ".txt", ".json"}:
            raise ValueError("Unexpected artifact type: " + str(relative))
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("Artifact too large")
        value = path.read_bytes()
        total += len(value)
        if len(result) >= MAX_FILES or total > MAX_SNAPSHOT_BYTES:
            raise ValueError("Artifact quota exceeded")
        result[str(relative)] = value.decode("utf-8")
    return result


def tree_hash(files):
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def artifact_path(folder, name):
    relative = Path(name)
    if (not name or relative.is_absolute() or any(p in {".", ".."} or p.startswith(".")
            for p in relative.parts)):
        raise ValueError("Artifact path escape")
    path = folder/relative
    for component in [folder] + [folder.joinpath(*relative.parts[:i]) for i in range(1,len(relative.parts)+1)]:
        if component.is_symlink():
            raise ValueError("Artifact symlink rejected")
    path.resolve().relative_to(folder.resolve())
    return path


def validate_files(files):
    if not isinstance(files, dict) or len(files)>MAX_FILES:
        raise ValueError("Artifact quota exceeded")
    total=0
    for name, content in files.items():
        if not isinstance(name,str) or not isinstance(content,str):
            raise ValueError("Invalid artifact")
        relative=Path(name)
        if relative.suffix not in {".py", ".md", ".txt", ".json"}:
            raise ValueError("Unexpected artifact type")
        if relative.suffix==".py" and (relative.stem in SHADOW_MODULES or any(p in SHADOW_MODULES for p in relative.parts[:-1])):
            raise ValueError("Candidate shadows a protected standard-library module")
        size=len(content.encode("utf-8"));total+=size
        if size>MAX_FILE_BYTES or total>MAX_SNAPSHOT_BYTES:
            raise ValueError("Artifact quota exceeded")


def write_snapshot(folder, files, previous=None):
    """Synchronize prior candidate assets only, preserving reviewer-owned extra tests."""
    validate_files(files)
    # Validate all removals/writes before touching the destination.
    paths={name:artifact_path(folder,name) for name in set(files)|set(previous or {})}
    folder.mkdir(parents=True, exist_ok=True)
    for name in set(previous or {})-set(files):
        path=paths[name]
        if path.exists():
            if not path.is_file():raise ValueError("Prior artifact is not a file")
            path.unlink()
    for name, text in files.items():
        path = paths[name]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def implementation_changes(before, after):
    def implementation(name):
        path=Path(name)
        return path.suffix==".py" and not path.name.startswith("test_") and "tests" not in path.parts
    return sorted(n for n in set(before)|set(after)
                  if implementation(n) and before.get(n)!=after.get(n))


def check_workspace_instructions(files):
    if files.get("AGENTS.md")!=WORKSPACE_INSTRUCTIONS:
        raise ValueError("Workspace safety instructions changed or removed")


def diff(before, after):
    return "".join("".join(difflib.unified_diff(before.get(n, "").splitlines(True),
        after.get(n, "").splitlines(True), fromfile="before/"+n, tofile="after/"+n))
        for n in sorted(set(before)|set(after)))


def init_repo(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder/"AGENTS.md").write_text(WORKSPACE_INSTRUCTIONS)
    (folder/"README.md").write_text("V-Lens Genesis isolated development exercise. The requirement is supplied by a real Agent.\n")
    commands = [["git", "init", "--quiet"], ["git", "add", "AGENTS.md", "README.md"],
        ["git", "-c", "user.name=Genesis Fixture", "-c", "user.email=genesis@localhost", "commit", "--quiet", "-m", "Isolated fixture baseline"]]
    for cmd in commands:
        subprocess.run(cmd, cwd=folder, check=True, capture_output=True)


def initialize(folder, agents):
    if folder.exists():
        raise ValueError("Run directory must be new; use resume for an existing run")
    folder.mkdir(parents=True, mode=0o700)
    with closing(RoomLedger(folder/"room.sqlite3")) as ledger:
        room = ledger.create_room("V-Lens Genesis 0.0.1 real development meeting")
        state = {"version": "vlens/0.0.1", "room": room, "stage": "proposal", "round": 0,
                 "turns": [], "participants": {}, "status": "ready", "repair_count": 0}
        for role, agent in zip("ABC", agents):
            workspace = folder/("workspace-"+role)
            init_repo(workspace)
            member = ledger.register(room["admin_token"], "agent", "Agent "+role,
                {"adapter": agent, "model_selection": "existing_adapter_configuration", "role": role},
                str(workspace), "native-session:"+role)
            state["participants"][role] = dict(member, adapter=agent, workspace=str(workspace), session="", cwd="")
        app=ledger.register(room['admin_token'],'application','Genesis Verification Service',
            {'protocol':'vlens/0.0.1','capability':'unittest.verify'},str(folder/'verification'), 'none')
        state['verification_app']=app
        save(folder/"state.json", state)
        return state


def event(ledger, state, role, kind, body, key):
    return ledger.publish(state["participants"][role]["token"], kind, body, key)


def save_turn_input(folder, turn, prompt):
    """Create a private bounded input without following a candidate-owned link.

    A repeated write after interruption is accepted only for identical existing
    bytes; a different/partial file is indeterminate and cannot be overwritten.
    """
    data = prompt.encode()
    if len(data) > 65536:
        raise RuntimeError("Meeting turn input quota exceeded")
    name = '.vlens-input-'+str(turn)+'.txt'
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        except FileExistsError:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb') as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode) or file.read(65537) != data:
                    raise RuntimeError("Existing turn input is not the same bounded regular file")
        else:
            with os.fdopen(fd, 'wb') as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
    finally:
        os.close(directory)
    return folder/name


def call(folder, state, ledger, adapter, role, prompt, writable):
    member = state["participants"][role]
    pending = state.get("pending")
    if not pending and state["turns"]:
        previous = state["turns"][-1]
        if previous.get('parsed') is not None and (previous.get("stage"),previous.get("round"),previous["role"]) == (state["stage"],state["round"],role):
            return previous["parsed"]
    if pending:
        if pending["role"] != role:
            raise RuntimeError("Pending turn role mismatch")
        task = adapter.current(pending["task_id"])
    else:
        if len(state["turns"]) >= MAX_TURNS:
            raise RuntimeError("Agent turn budget exhausted")
        if state.get('recovery_note'):
            prompt='上次同一会话的执行因为时限结束，代码与测试保留。请基于已有工作继续收尾，不需要重新实现或重复大规模检查。原因：'+state['recovery_note']+'\n'+prompt
        original_prompt = prompt
        # Reject secret-bearing or oversized content before it can be staged in
        # an Agent-owned workspace. submit repeats the same policy validation.
        adapter.validate_policy_text(original_prompt, writable)
        if len(prompt) > 5500:
            if len(prompt.encode()) > 65536:
                raise RuntimeError("Meeting turn input quota exceeded")
            # Full context stays in this participant's own workspace. The driver,
            # not a human, delivers it; no truncation of failed tests/findings.
            input_path=save_turn_input(Path(member["cwd"] or member["workspace"]), len(state["turns"]), prompt)
            prompt='请读取当前委托的完整输入文件 '+str(input_path)+'，完成其中的会议任务。最后一行 RESULT: 后跟有效JSON对象。'
        task = adapter.submit(member["adapter"], prompt, member["workspace"], writable,
                              member["session"], member["cwd"], policy_text=original_prompt)
        state["pending"] = {"task_id": task["id"], "role": role}
        save(folder/"state.json", state)
    if not task:
        raise RuntimeError("Hub task unavailable")
    task = adapter.execute(task)
    if task["status"] not in {"completed", "accepted"}:
        state["status"] = task["status"]
        state["blocking_reason"] = task.get("restricted") or task.get("error") or task["status"]
        save(folder/"state.json", state)
        raise RuntimeError("Hub turn " + task["id"] + ": " + task["status"])
    session = task.get("native_session")
    cwd = task.get("native_cwd") or (task.get("worktree") or {}).get("path") or member["workspace"]
    if not session or not task.get("child_pid"):
        raise RuntimeError("No observed native session/process evidence")
    if member["session"] and member["session"] != session:
        raise RuntimeError("Native session unexpectedly changed")
    for other_role, other in state["participants"].items():
        if other_role != role and other["session"] == session:
            raise RuntimeError("Agent native sessions are not independent")
    text = task.get("result", "")
    parsed = result_json(text)
    member.update(session=session, cwd=str(cwd))
    ledger.bind_runtime(state["room"]["admin_token"], member["id"], task["id"], session, str(cwd))
    ledger.join(member["token"])
    record = dict(adapter.metadata(task), role=role, result=text, parsed=parsed,
                  stage=state["stage"], round=state["round"])
    trace=adapter.trace(task)
    record["trace"]={k:v for k,v in trace.items() if k!="text"}
    (folder/(task["id"]+".trace.txt")).write_text(trace["text"])
    state["turns"].append(record)
    state.pop("pending", None)
    state.pop('recovery_note',None)
    state["status"] = "running"
    state.pop('error',None)
    state.pop('blocking_reason',None)
    event(ledger, state, role, "discussion", {"text": text, "hub_task_id": task["id"]}, task["id"])
    save(folder/"state.json", state)
    print(json.dumps({"role": role, "task": task["id"], "status": task["status"], "stage": state["stage"]}), flush=True)
    return parsed


def verify(folder, files, round_number):
    validate_files(files)
    expected_hash=tree_hash(files)
    receipt_path=folder/("verification-"+str(round_number)+".json")
    harness=Path(__file__).with_name("test_harness.py").resolve()
    harness_hash=hashlib.sha256(harness.read_bytes()).hexdigest()
    if receipt_path.exists():
        receipt=json.loads(receipt_path.read_text())
        if (receipt.get("complete") is not True or receipt.get("input_sha256")!=expected_hash
                or receipt.get("harness_sha256")!=harness_hash):
            raise RuntimeError("Existing verification receipt does not match this request")
        return receipt
    target = folder/("verification-"+str(round_number))
    # Existing directory without a durable complete receipt is indeterminate.
    # Never rerun it or mix old files into the next test invocation.
    if target.exists():raise RuntimeError("Verification state is indeterminate; no automatic replay")
    target.mkdir()
    write_snapshot(target, files)
    log = folder/("verification-"+str(round_number)+".log")
    structured = folder/("verification-"+str(round_number)+".unittest.json")
    if log.exists() or structured.exists():raise RuntimeError("Verification output already exists")
    command = [sys.executable, "-I", "-S", "-B", str(harness), str(target), str(structured)]
    # This executes the authorized isolated test project, not arbitrary model-proposed argv.
    env = {k:v for k,v in os.environ.items() if k in {"PATH","TMPDIR","LANG","LC_ALL","SYSTEMROOT"}}
    start = time.monotonic()
    with log.open("wb") as output:
        proc = subprocess.Popen(command, cwd=target, stdout=output, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True)
        try:
            while proc.poll() is None:
                if time.monotonic()-start > 45 or log.stat().st_size > MAX_LOG_BYTES or (folder/"STOP").exists():
                    os.killpg(proc.pid, 9)
                    proc.wait()
                    raise RuntimeError("Verification cancelled or quota exceeded")
                time.sleep(.1)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, 9)
                proc.wait()
    output = log.read_text(errors="replace")[:MAX_LOG_BYTES]
    if not structured.is_file() or structured.stat().st_size>8192:
        raise RuntimeError("Missing bounded structured unittest result")
    result=json.loads(structured.read_text())
    counts=[result.get(k) for k in ["tests","failures","errors","skipped","unexpected_successes"]]
    if (result.get("format")!="vlens.unittest-result/1" or any(type(n) is not int or n<0 for n in counts)
            or type(result.get("successful")) is not bool
            or proc.returncode!=(0 if result["successful"] else 1)):
        raise RuntimeError("Invalid structured unittest result")
    # Refuse receipts for tests that changed the supplied source tree.
    if snapshot(target)!=files:raise RuntimeError("Verification changed candidate artifacts")
    receipt = {"argv": command, "cwd": str(target), "exit_code": proc.returncode,
               "elapsed_seconds": time.monotonic()-start, "input_sha256": expected_hash,
               "tests":result["tests"], "test_result":result,"output": output,
               "harness_sha256":harness_hash,"complete":True,
               "isolation": "separate directory, same macOS user; not a hostile-code sandbox"}
    save(receipt_path, receipt)
    return receipt


def verify_application(folder,state,files):
    validate_files(files)
    input_hash=tree_hash(files)
    record_path=folder/('application-'+str(state['round'])+'.json')
    if record_path.exists():
        record=json.loads(record_path.read_text())
        if record.get('input_sha256')!=input_hash:
            raise RuntimeError('Verification application input changed')
        if record.get('state')=='completed':
            if (record.get('participant_id')!=state['verification_app']['id'] or
                    record.get('receipt',{}).get('complete') is not True or
                    record['receipt'].get('input_sha256')!=input_hash):
                raise RuntimeError('Invalid completed application evidence')
            state['application_observation']=record['observation']
            return record['receipt']
        raise RuntimeError('Verification application state is indeterminate; no automatic replay')
    challenge=secrets.token_hex(24)
    record={'state':'starting','input_sha256':input_hash,'challenge':challenge,
            'round':state['round'],'participant_id':state['verification_app']['id']}
    save(record_path,record)
    request={'run_dir':str(folder),'token':state['verification_app']['token'],
             'files':files,'round':state['round'],'challenge':challenge}
    proc=subprocess.Popen([sys.executable,'-B','-m','Genesis.verification_app'],
        cwd=Path(__file__).resolve().parents[1],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,start_new_session=True)
    record['state']='running';record['pid']=proc.pid;save(record_path,record)
    try:
        stdout,stderr=proc.communicate(json.dumps(request).encode(),timeout=60)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid,9);proc.wait();raise RuntimeError('Verification application timed out')
    if proc.returncode or len(stdout)>400000:
        raise RuntimeError('Verification application failed: '+stderr.decode(errors='replace')[-1000:])
    response=json.loads(stdout)
    if response.get('challenge')!=challenge or response.get('pid')!=proc.pid:
        raise RuntimeError('Application handshake mismatch')
    receipt=response.get('receipt',{})
    if receipt.get('complete') is not True or receipt.get('input_sha256')!=input_hash:
        raise RuntimeError('Application returned mismatched evidence')
    state['application_observation']={'participant_id':state['verification_app']['id'],
        'pid':proc.pid,'handshake':'local pipe challenge matched','independent_process':True,
        'attestation':'trusted same-user parent; no OS code signature attestation'}
    record.update(state='completed',receipt=receipt,observation=state['application_observation'])
    save(record_path,record)
    return receipt


def run(folder, state):
    with closing(RoomLedger(folder/"room.sqlite3")) as ledger:
        return _run_meeting(folder, state, ledger)


def _run_meeting(folder, state, ledger):
    adapter = HubAdapter()
    suffix = '\n最后仅一行 RESULT: 后跟有效JSON对象（限2500字），禁止Markdown围栏。过程真实执行，不要委派给其他Agent。'
    while state["stage"] != "finished":
        if (folder/"STOP").exists():
            raise RuntimeError("Human stop requested")
        stage = state["stage"]
        if stage == "proposal":
            answer = call(folder,state,ledger,adapter,"A",
                "你是V-Lens会议中的独立需求Agent A。请提出一个真实有用的小型Python标准库开发需求，"
                "用于会议事件去重、字幕修订或任务状态处理，三选一由你决定。范围1个实现文件和unittest，"
                "给明确接口、输入输出、至少5个验收边界。不要写实现，不要预设B或C的回答。"
                'JSON字段objective(string), acceptance(array of strings), question_for_b(string)。'+suffix,False)
            if not isinstance(answer.get("objective"), str) or not isinstance(answer.get("acceptance"), list):
                raise ValueError("Invalid proposal")
            state["proposal"] = answer
            event(ledger,state,"A","proposal",answer,"proposal")
            state["stage"] = "implement"
        elif stage in {"implement", "repair"}:
            context = {"proposal":state["proposal"]}
            if state.get('host_constraints'):context['host_constraints']=state['host_constraints']
            if stage == "repair": context["review"] = state["review"]
            answer = call(folder,state,ledger,adapter,"B",
                "你是独立实现Agent B。会议程序自动转来A的需求和可能的C审查。请自主创建具体工作计划，"
                "在当前隔离工作区实际修改Python代码并编写、运行unittest。只使用标准库；最多24文件512KiB。"
                "若C指出问题，分析复现后修复，保留测试；不为演示制造故障。"
                '返回JSON字段 task_title, plan, response_to_a, changes, test_result。会议数据：'+json.dumps(context,ensure_ascii=False)+suffix,True)
            files = snapshot(Path(state["participants"]["B"]["cwd"]))
            check_workspace_instructions(files)
            before = state.get("implementation", {})
            if not any(n.endswith(".py") for n in files):raise ValueError("No real Python artifact")
            delta = diff(before,files)
            (folder/("implementation-"+str(state["round"])+".diff")).write_text(delta)
            write_snapshot(folder/("implementation-"+str(state["round"])),files)
            changed_implementation=implementation_changes(before,files)
            state["pending_repair"] = (dict(round=state["round"],changes=changed_implementation,
                source_review=state["review"],input_sha256=tree_hash(files))
                if stage=="repair" and changed_implementation
                and state.get("review",{}).get("verdict")=="changes_requested" else None)
            state["implementation"] = files
            state["implementation_reply"] = answer
            event(ledger,state,"B","task",answer,"implementation-"+str(state["round"]))
            # Copy only bounded, allowlisted textual artifacts to C's independent worktree.
            reviewer = Path(state["participants"]["C"]["cwd"] or state["participants"]["C"]["workspace"])
            write_snapshot(reviewer, files, previous=state.get("reviewer_candidate_manifest",before))
            state["reviewer_candidate_manifest"]=files
            if not state["participants"]["C"]["session"]:
                subprocess.run(["git","add","."],cwd=reviewer,check=True,capture_output=True)
                subprocess.run(["git","-c","user.name=Genesis Fixture","-c","user.email=genesis@localhost",
                    "commit","--quiet","-m","Candidate supplied by Agent B"],cwd=reviewer,check=True,capture_output=True)
            state["stage"] = "review"
        elif stage == "review":
            review_scope=''
            if state.get('review_scope')=='resources':
                review_scope='本轮是在首轮功能验收通过后追加的真实资源审查。用户原始约束要求不得无上限生成缓存。请实际检查持续输入/flush下的内部状态增长、异常后的资源释放；测试数可少而精。不要制造故障，不要把首轮功能通过改写为失败；若有可复现的无限增长或资源问题，写明实际命令、观察及合理修复要求。\n'
            answer = call(folder,state,ledger,adapter,"C",
                review_scope+"你是独立验收Agent C。当前工作区是B代码的独立副本。根据A的需求独立运行unittest，"
                "增加自己的边界测试test_review.py并实际执行，检查实现。不要改实现文件。"
                "只报告真实缺陷，不能编造失败。若发现缺陷verdict=changes_requested，否则accepted。"
                'JSON字段verdict, findings(array), commands(array), test_result, question_for_b。需求：'+
                json.dumps(state["proposal"],ensure_ascii=False)+suffix,True)
            if answer.get("verdict") not in {"accepted","changes_requested"}:raise ValueError("Invalid review verdict")
            files = snapshot(Path(state["participants"]["C"]["cwd"]))
            check_workspace_instructions(files)
            for name, content in state["implementation"].items():
                if not name.startswith("test_") and files.get(name)!=content:
                    raise ValueError("Reviewer changed implementation: "+name)
            receipt = verify_application(folder,state,files)
            state["review"] = answer
            state["verification"] = receipt
            event(ledger,state,"C","review",answer,"review-"+str(state["round"]))
            if answer["verdict"] == "changes_requested" or receipt["exit_code"] != 0 or receipt["tests"] == 0:
                state["review"]["independent_receipt"] = receipt
                if state["round"] >= 2:raise RuntimeError("Repair round budget exhausted")
                state["round"] += 1
                state["stage"] = "repair"
            else:
                repair=state.get("pending_repair")
                if repair and repair["round"]==state["round"] and repair["input_sha256"]==tree_hash(state["implementation"]):
                    verified=state.setdefault("verified_repairs",[])
                    if not any(item["round"]==repair["round"] for item in verified):
                        verified.append(dict(repair,review=answer,verification_sha256=receipt["input_sha256"]))
                    state["repair_count"]=len(verified)
                state["stage"] = "confirm"
        elif stage == "confirm":
            owner_workspace=Path(state['participants']['A']['cwd'] or state['participants']['A']['workspace'])
            write_snapshot(owner_workspace,state['implementation'],previous=state.get('owner_candidate_manifest',{}))
            state['owner_candidate_manifest']=state['implementation']
            answer = call(folder,state,ledger,adapter,"A",
                "会议程序自动转来B成果及C独立复核，最终实现源码已放在你的当前工作区供读取。请根据最初需求和追加资源约束确认或拒绝，不能假设测试通过就全满足。"
                '返回JSON字段accepted(boolean),reason。会议结果：'+json.dumps({"proposal":state["proposal"],
                "host_constraints":state.get('host_constraints',[]),
                "implementation":state["implementation_reply"],"review":state["review"],
                "verification":state["verification"]},ensure_ascii=False)+suffix,False)
            event(ledger,state,"A","decision",answer,"final-decision-"+str(state['round']))
            if answer.get("accepted") is not True:raise RuntimeError("Agent A did not accept")
            state["stage"] = "finished"
            state["status"] = "accepted" if state["repair_count"] else "accepted_without_repair_path"
        else:raise RuntimeError("Unknown stage")
        save(folder/"state.json",state)
    for participant in state['participants'].values():
        ledger.leave(participant['token'])
    export(folder,state,ledger)


def export(folder,state,ledger):
    report = {"version":state["version"],"status":state["status"],"repair_count":state["repair_count"],
        "participants": [{k:v for k,v in p.items() if k!="token"} for p in state["participants"].values()],
        "turns":state["turns"],"verification":state.get("verification"),
        "events":ledger.events(state["room"]["admin_token"]),
        "application":state.get('application_observation'),
        "policy_findings":state.get('policy_findings',[]),
        "genesis_complete":state["status"]=="accepted"}
    save(folder/"report.json",report)


def recover_failed(folder,state,reason):
    """Explicit, audited continuation after inspecting a timed-out attempt; never an automatic retry."""
    if not reason or len(reason)>1000:raise ValueError('A bounded recovery reason is required')
    pending=state.get('pending')
    if not pending:raise RuntimeError('No pending failed task')
    adapter=HubAdapter();task=adapter.current(pending['task_id'])
    if task.get('status')!='failed' or task.get('error_kind') not in {'timeout','no_result'}:
        raise RuntimeError('Recovery only supports an inspected terminal timeout/no-result; approvals remain mandatory')
    if not task.get('native_session') or not task.get('native_cwd'):
        raise RuntimeError('Cannot continue without an observed original session and workspace')
    role=pending['role'];member=state['participants'][role]
    if member['session'] and member['session']!=task['native_session']:raise RuntimeError('Session mismatch')
    member.update(session=task['native_session'],cwd=task['native_cwd'])
    with closing(RoomLedger(folder/"room.sqlite3")) as ledger:
        ledger.join(member['token'])
        ledger.bind_runtime(state['room']['admin_token'],member['id'],task['id'],member['session'],member['cwd'])
        trace=adapter.trace(task);(folder/(task['id']+'.trace.txt')).write_text(trace['text'])
        state['turns'].append(dict(adapter.metadata(task),role=role,stage=state['stage'],round=state['round'],
            parsed=None,recovery_reason=reason,trace={k:v for k,v in trace.items() if k!='text'}))
        event(ledger,state,role,'status',{'hub_task_id':task['id'],'status':'failed','error_kind':task['error_kind'],
            'recovery_reason':reason},'failure-'+task['id'])
        state.pop('pending');state['status']='ready';state['recovery_note']=reason
        save(folder/'state.json',state)
        export(folder,state,ledger)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["start","resume","status","stop","recover","audit-resources"])
    parser.add_argument("--run-dir",required=True,type=Path)
    parser.add_argument("--agents",nargs=3,default=["deepseek"]*3)
    parser.add_argument('--reason')
    args=parser.parse_args();folder=args.run_dir.resolve()
    if args.action=="start":state=initialize(folder,args.agents)
    else:state=json.loads((folder/"state.json").read_text())
    if args.action=="status":
        view={k:state.get(k) for k in ["version","stage","status","round","pending","blocking_reason"]}
        if state.get('pending'):
            task=HubAdapter().current(state['pending']['task_id'])
            view['observed_hub_status']=task.get('status') if task else 'unknown'
        print(json.dumps(view,ensure_ascii=False));return
    if args.action=="stop":
        (folder/"STOP").touch()
        if state.get("pending"):HubAdapter().cancel(state["pending"]["task_id"])
        with closing(RoomLedger(folder/"room.sqlite3")) as ledger:
            ledger.stop(state["room"]["admin_token"])
        print("Stop requested");return
    with (folder/"runner.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.action=='recover':
            recover_failed(folder,state,args.reason)
        if args.action=='audit-resources':
            if state['stage']!='finished' or state['status']!='accepted_without_repair_path' or state.get('pending'):
                raise RuntimeError('Resource audit requires a completed functional acceptance with no pending task')
            state['prior_functional_acceptance']={'status':state['status'],'turn_count':len(state['turns'])}
            state.update(stage='review',status='ready',round=state['round']+1,review_scope='resources',
                host_constraints=['持续运行必须有界，不得无上限生成缓存；检查真实增长，发现问题再修复。'])
            save(folder/'state.json',state)
        try:run(folder,state)
        except Exception as exc:
            state["error"] = str(exc)
            if state["status"] not in {"awaiting_approval","queued","running"}:state["status"]="blocked"
            save(folder/"state.json",state)
            with closing(RoomLedger(folder/"room.sqlite3")) as ledger:
                export(folder, state, ledger)
            print(str(exc),file=sys.stderr);raise SystemExit(2)


if __name__=="__main__":main()
