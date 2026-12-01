"""Run a project-scoped Gemini design, Codex build, and candidate review."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import re
import shutil
import subprocess
import sys
import tempfile
import time

from gemini_review import MODEL, ReviewError, review as gemini_review


BRIDGE = Path(__file__).with_name("gemini_review.py")
RULES = BRIDGE.parent.parent / "rules" / "GEMINI.md"
FRONTEND = BRIDGE.parent.parent / "references" / "upstream" / "gemini-frontend-design" / "SKILL.md"
BEGIN = "<!-- multi-model-teamwork:begin -->"
END = "<!-- multi-model-teamwork:end -->"
PREVIOUS_RULE_SHA256 = "35a1a1153cb4caa91b6b3c62e08d1143a3d31a8fd36d2edf58d716935c085896"
PROJECT_RULE = f"""{BEGIN}
## 双模型制作
- 主控先核对项目入口、已确认设计和验收目标。明确的小改直接做。关键未定方向按 $multi-model-teamwork 的独立提案流程。
- 开局确认核心玩法并写入项目设计记录。美术制作沿用已确认的规则、输入和结算。需要调整玩法时，先拿证据确认取舍，再更新设计记录。
- 有具体视觉选择的界面、场景或反馈任务，准备真实基线和锁定项后用该 Skill 的 scripts/teamwork.py 美术派工。Gemini 发美术制作和返工单，主控负责隔离工作区、提交候选和工程验收。
- 通过脚本收到「工作器任务」时按任务单实现，仅修改允许范围，交回结果和自测。主控接手复验。
{END}"""


class WorkflowError(Exception):
    pass


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return path.read_text(encoding="utf-8-sig")


def required_text(path):
    body = read(path).strip()
    if not body:
        raise WorkflowError(f"内容为空：{path}")
    return body


def put(path, body):
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(body + "\n")


def save(path, result):
    put(path, json.dumps(result, ensure_ascii=False, indent=2))


def load(path):
    return json.loads(read(path))


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run_git(project, *args):
    return subprocess.check_output(
        ["git", "-C", str(project), *args], encoding="utf-8", errors="surrogateescape"
    )


def project_root(project):
    return Path(run_git(project, "rev-parse", "--show-toplevel").strip()).resolve()


def head(project):
    return run_git(project, "rev-parse", "HEAD").strip()


def require_clean(project):
    if run_git(project, "status", "--porcelain", "--untracked-files=all"):
        raise WorkflowError("使用干净的候选提交。主控先检查和提交改动，再取证或复验。")


def install(args):
    path = args.project / "AGENTS.md"
    if path.is_symlink() or (args.project / "AGENTS.override.md").is_file():
        raise WorkflowError("请核对项目实际加载的规则文件，再手动合并协作规则。")
    contents = path.read_bytes() if path.exists() else b""
    contents.decode("utf-8-sig")
    start, end = BEGIN.encode(), END.encode()
    if start in contents or end in contents:
        if contents.count(start) != 1 or contents.count(end) != 1 or contents.index(start) > contents.index(end):
            raise WorkflowError("现有 AGENTS.md 的协作标记不成对，请先检查文件。")
        left, right = contents.index(start), contents.index(end) + len(end)
        current = contents[left:right].replace(b"\r\n", b"\n")
        expected = PROJECT_RULE.encode("utf-8")
        if current == expected:
            return {"status": "already_configured", "path": str(path)}
        if hashlib.sha256(current).hexdigest() != PREVIOUS_RULE_SHA256:
            raise WorkflowError("此项目的协作段已经自定义。请手动合并新版美术派工约定。")
        if b"\r\n" in contents[left:right]:
            expected = expected.replace(b"\n", b"\r\n")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temp = Path(output.name)
            output.write(contents[:left] + expected + contents[right:])
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return {"status": "upgraded", "path": str(path)}
    with path.open("ab") as file:
        if contents.strip():
            file.write(b"\n\n")
        file.write((PROJECT_RULE + "\n").encode("utf-8"))
    return {"status": "configured", "path": str(path)}


def normalize_scope(items):
    prefixes = []
    for item in items:
        path = Path(item)
        if not item or path.is_absolute() or path.drive or ".." in path.parts or item in {".", "./"}:
            raise WorkflowError(f"改动范围使用项目内的具体文件或目录：{item}")
        if "\\" in item or path.as_posix() == ".":
            raise WorkflowError(f"改动范围使用 / 分隔的仓库相对路径：{item}")
        prefixes.append(path.as_posix())
    return prefixes


def verify_paths(names, allowed):
    outside = sorted({name for name in names if name and not any(
        name == prefix or name.startswith(prefix + "/") for prefix in allowed
    )})
    if outside:
        raise WorkflowError(f"改动越界：{', '.join(outside)}")


def changes(project, base, *refs):
    return run_git(project, "diff", "--no-renames", "--name-only", "-z", base, *refs, "--").split("\0")


def plan_record(args):
    plan = load(args.round / "plan.json")
    if Path(plan["project"]) != args.project:
        raise WorkflowError("这份制作指令属于另一个项目目录。")
    materials = [plan["brief"], plan["rules"], *plan["images"]]
    materials.extend(plan[key] for key in ("gameplay_lock", "frontend") if key in plan)
    for item in materials:
        if digest(args.round / item["file"]) != item["sha256"]:
            raise WorkflowError(f"开工材料已变化：{item['file']}")
    return plan


def snapshot(path, folder, name):
    path = path.resolve(strict=True)
    if not path.is_file() or not path.stat().st_size:
        raise WorkflowError(f"需要有效文件：{path}")
    target = folder / name
    shutil.copyfile(path, target)
    return {"file": name, "sha256": digest(target)}


def call_gemini(args, role, prompt, images, log, session=None):
    cmd = [sys.executable, str(BRIDGE), "--role", role, "--prompt-file", str(prompt),
           "--timeout", str(args.timeout)]
    if args.windows_proxy:
        cmd.append("--windows-proxy")
    if session:
        cmd.extend(["--resume-session", session])
    for image in images:
        cmd.extend(["--image", str(image)])
    emit({"status": "calling", "model": MODEL, "role": role, "images": len(images)})
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=args.timeout + 15)
    put(log, result.stdout.strip() or result.stderr.strip())
    if result.returncode:
        raise WorkflowError(f"Gemini 未返回有效决定，见 {log}")
    response = json.loads(result.stdout)
    content = response["reply"].strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S)
    payload = json.loads(fenced.group(1) if fenced else content)
    if not isinstance(payload, dict) or not response.get("session_id"):
        raise WorkflowError(f"Gemini 回执结构不完整，见 {log}")
    emit({"status": "received", "model": response["model"], "seconds": response["seconds"],
          "resumed": response["resumed"]})
    return response["session_id"], payload


def call_director(args, plan, folder, prompt, images, session=None):
    from gemini_director import ACP_TOOL, server_for

    server = server_for(args, folder, plan)
    request = SimpleNamespace(prompt_file=prompt, image=images, role="art-dispatch",
                              windows_proxy=args.windows_proxy, resume_session=session,
                              timeout=args.timeout + args.worker_timeout)
    emit({"status": "calling", "model": MODEL, "role": "art-dispatch",
          "images": len(images), "frontend_skill": "frontend" in plan})
    start = time.monotonic()
    try:
        response = gemini_review(request, start, mcp_servers=[server], permitted_tool=ACP_TOOL)
    except (ReviewError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        save(folder / "gemini.raw.json", {"status": "error", "error": str(exc)})
        raise WorkflowError(f"Gemini 美术指挥回合未完整返回，查看 {folder}") from exc
    save(folder / "gemini.raw.json", response)
    emit({"status": "received", "model": MODEL, "seconds": round(time.monotonic() - start, 1),
          "resumed": response["resumed"]})
    receipt = folder / "order.json"
    return response, load(receipt) if receipt.is_file() else None


def director_context(args, plan):
    text = "\n\n".join(required_text(args.round / plan[field]["file"])
                         for field in ("rules", "brief", "gameplay_lock"))
    if "frontend" in plan:
        text += ("\n\n以下是 Google 官方前端设计指南。结合已锁定的玩法、美术和素材限制取用适用部分。\n"
                 + required_text(args.round / plan["frontend"]["file"]))
    return text


def start_art_direction(args, plan):
    plan["direct_art"] = args.direct_art
    plan["gameplay_lock"] = snapshot(args.gameplay_lock, args.round, "gameplay-lock.txt")
    if args.direct_art == "interface":
        plan["frontend"] = snapshot(FRONTEND, args.round, "frontend-skill.md")
    folder = new_attempt(args.round / "design-dispatch")
    prompt = folder / "design-request.txt"
    put(prompt, director_context(args, plan) +
        "\n\n本轮已授权美术范围：" + ", ".join(plan["allowed"]) +
        "\n确认素材足以做具体决定后，直接调用 dispatch_codex 发第一张美术工单。"
        "工单包含位置、改法和通过条件。除 dispatch_codex 外不要调用任何工具。若素材不足或者需要改动已锁定规则，说明要补什么，暂停派工。"
        "收到工作器回执后，只汇报开工或失败，留待同版本截图复审。")
    response, order = call_director(args, plan, folder, prompt,
        [args.round / item["file"] for item in plan["images"]])
    if order is None:
        raise WorkflowError(f"Gemini 没有完成派工。查看 {folder / 'gemini.raw.json'}")
    if head(args.project) != plan["base"]:
        raise WorkflowError("首张工单完成时基线提交已经变化。")
    plan.update(session=response["session_id"], directives=order["directives"], received_at=now())
    save(args.round / "plan.json", plan)
    save(args.round / "build.json", {
         "base": plan["base"], "finished_at": now(), "source": order["source"]})
    return {"status": "build_returned", "base": plan["base"],
            "source": order["source"], "files": order["files"]}


def review_art_direction(args, plan, revision, folder, evidence, images):
    args.worker_model = plan.get("worker_model")
    args.worker_effort = plan.get("worker_effort")
    args.worker_timeout = plan["worker_timeout"]
    prompt = folder / "review-request.txt"
    put(prompt, director_context(args, plan) + "\n\n候选提交 " + revision +
        "\n最初的制作判断\n" + json.dumps(plan["directives"], ensure_ascii=False) +
        "\n当前候选在实际入口的证据\n" + required_text(folder / evidence["file"]) +
        "\n若存在具体的美术偏差且可在授权范围内修复，调用 dispatch_codex 直接发返工单。"
        "返工后须重新取证；若材料不足或需要改已定玩法，说明缺口并保持待验。"
        '\n最终返回 JSON：{"verdict":"pass|changes|insufficient","observations":"按证据写清结论"}。')
    response, order = call_director(args, {**plan, "base": revision}, folder, prompt,
        [folder / item["file"] for item in images], plan["session"])
    if order:
        # The inspected commit has already been superseded. Even a pass in the prose is stale.
        return {"verdict": "changes", "observations": "Gemini 已直接发返工单。提交新候选后重新实测与复审。",
                "source": order["source"], "directives": order["directives"]}
    content = response["reply"].strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S)
    result = json.loads(fenced.group(1) if fenced else content)
    if not isinstance(result, dict):
        raise WorkflowError("Gemini 美术复审缺少有效结论。")
    # Dispatch provenance comes from the MCP receipt, never from model prose.
    return {key: result.get(key) for key in ("verdict", "observations")}


def validate_directives(result):
    if result.get("decision") != "ready":
        reason = result.get("reason")
        detail = f" {reason}" if isinstance(reason, str) and reason.strip() else ""
        raise WorkflowError("Gemini 未确认可以制作。查看原始回复并处理待决项。" + detail)
    rows = result.get("directives")
    if not isinstance(rows, list) or not rows or not all(
        isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key].strip()
        for key in ("location", "change", "acceptance")) for row in rows
    ):
        raise WorkflowError("Gemini 指令缺少对象、改法或可观察的验收结果。")
    return rows


def plan(args):
    require_clean(args.project)
    revision = head(args.project)
    allowed = normalize_scope(args.allow)
    direct_art = getattr(args, "direct_art", None)
    if direct_art and not args.gameplay_lock:
        raise WorkflowError("Gemini 美术直接派工需要 --gameplay-lock 指向已确认的玩法和约束。")
    args.round.mkdir(parents=True, exist_ok=False)
    brief = snapshot(args.brief, args.round, "brief.txt")
    rules = snapshot(RULES, args.round, "GEMINI.md")
    images = [snapshot(img, args.round, f"baseline-{i}{img.suffix.lower()}")
              for i, img in enumerate(args.image, 1)]
    if direct_art:
        return start_art_direction(args, {
            "project": str(args.project), "base": revision, "allowed": allowed,
            "brief": brief, "rules": rules, "images": images, "worker_timeout": args.worker_timeout,
            "worker_model": args.worker_model, "worker_effort": args.worker_effort,
        })
    prompt = args.round / "design-request.txt"
    put(prompt, required_text(args.round / rules["file"]) + "\n\n" +
        required_text(args.round / brief["file"]) + "\n\n" +
        "基线提交 " + revision + "\n仅返回 JSON。可开工时 decision 为 ready，有关键待决时为 blocked。"
        '结构为 {"decision":"ready","directives":[{"location":"界面位置或动作阶段",'
        '"change":"具体制作指令","acceptance":"可观察的通过条件"}],"reason":"简短理由"}。' +
        "每条指令须可执行。最多给五条，覆盖与玩家体验相关的具体取舍。")
    session, result = call_gemini(
        args, "round-plan", prompt, [args.round / img["file"] for img in images],
        args.round / "gemini-plan.raw.json"
    )
    directives = validate_directives(result)
    require_clean(args.project)
    if head(args.project) != revision:
        raise WorkflowError("开工期间项目基线变化，请从同一基线另开轮次。")
    save(args.round / "plan.json", {
        "project": str(args.project), "base": revision, "allowed": allowed, "session": session,
        "brief": brief, "rules": rules, "images": images, "directives": directives, "received_at": now(),
    })
    return {"status": "design_ready", "base": revision, "directives": directives}


def build(args):
    plan = plan_record(args)
    lock = Path(run_git(
        args.project, "rev-parse", "--path-format=absolute", "--git-path", "teamwork-build.lock"
    ).strip())
    try:
        put(lock, str(args.round))
    except FileExistsError as exc:
        raise WorkflowError("该候选目录已有工作器锁。退出异常时，先确认旧工作器已停止再检查该锁。") from exc
    try:
        return run_worker(args, plan)
    finally:
        lock.unlink()


def run_worker(args, plan):
    require_clean(args.project)
    if head(args.project) != plan["base"]:
        raise WorkflowError("工作器必须从已评审的基线开工。")
    executable = shutil.which("codex")
    if not executable:
        raise WorkflowError("找不到已登录的 Codex CLI。")
    task = (
        "工作器任务。只实现下列具体指令。主控负责调度、审查、提交和发布。"
        "保留锁定约束，完成仓库内轻量自测后交回实际改动和结果。浏览器、线上和最终证据由主控验证。\n\n"
        + required_text(args.round / plan["brief"]["file"]) + "\n\n"
        + "允许修改的文件或目录\n" + "\n".join(plan["allowed"]) + "\n\n"
        + "Gemini 制作指令\n" + json.dumps(plan["directives"], ensure_ascii=False, indent=2)
    )
    if (args.round / "build.json").exists():
        raise WorkflowError("本轮工作器已交回。主控可在复审后继续修订候选。")
    attempt = new_attempt(args.round / "build")
    put(attempt / "worker-task.txt", task)
    command = [executable, "exec", "--ephemeral", "--json", "--sandbox", "workspace-write"]
    if args.worker_model:
        command.extend(["--model", args.worker_model])
    if args.worker_effort:
        command.extend(["--config", f'model_reasoning_effort="{args.worker_effort}"'])
    with (attempt / "worker-events.jsonl").open("xb") as log:
        result = subprocess.run(
            [*command, "-"],
            cwd=args.project, input=task.encode("utf-8"), stdout=log, stderr=subprocess.STDOUT,
            timeout=args.timeout,
        )
    if result.returncode:
        raise WorkflowError(f"Codex 工作器失败，见 {attempt / 'worker-events.jsonl'}")
    if head(args.project) != plan["base"]:
        raise WorkflowError("工作器改变了提交。主控需检查该工作目录。")
    names = changes(args.project, plan["base"]) + run_git(
        args.project, "ls-files", "--others", "--exclude-standard", "-z"
    ).split("\0")
    verify_paths(names, plan["allowed"])
    if not any(names):
        raise WorkflowError("工作器没有交回文件改动。")
    save(args.round / "build.json", {"base": plan["base"], "finished_at": now()})
    return {"status": "build_returned", "files": sorted(set(filter(None, names)))}


def candidate(args):
    plan = plan_record(args)
    build_receipt = load(args.round / "build.json")
    if build_receipt["base"] != plan["base"]:
        raise WorkflowError("派工回执不属于本轮。")
    require_clean(args.project)
    current = head(args.project)
    if current == plan["base"] or not any(changes(args.project, plan["base"], current)):
        raise WorkflowError("主控须审查并提交实际候选改动。")
    run_git(args.project, "merge-base", "--is-ancestor", plan["base"], current)
    verify_paths(changes(args.project, plan["base"], current), plan["allowed"])
    return plan, current


def new_attempt(directory):
    directory.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{time.time_ns():020d}-", dir=directory))


def latest(directory):
    if directory.is_dir():
        attempts = sorted(item for item in directory.iterdir() if item.is_dir())
        if attempts:
            return attempts[-1]
    raise WorkflowError("当前候选缺同版本的工程测试或 Gemini 设计复审。")


def engineering(args):
    _, revision = candidate(args)
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        raise WorkflowError("请在 -- 后提供项目的实际测试命令。")
    folder = new_attempt(args.round / f"engineering-{revision}")
    with (folder / "output.txt").open("xb") as log:
        executable = shutil.which(command[0])
        if not executable:
            raise WorkflowError(f"找不到测试程序：{command[0]}")
        result = subprocess.run([executable, *command[1:]], cwd=args.project, stdout=log,
                                stderr=subprocess.STDOUT, timeout=args.timeout)
    _, current = candidate(args)
    if current != revision:
        raise WorkflowError("运行测试期间候选发生变化。")
    save(folder / "result.json", {"candidate": revision, "exit_code": result.returncode, "at": now()})
    if result.returncode != 0:
        raise WorkflowError(f"工程测试失败，见 {folder / 'output.txt'}")
    return {"status": "engineering_pass", "candidate": revision}


def review(args):
    plan, revision = candidate(args)
    if args.candidate != revision:
        raise WorkflowError("证据对应的提交与当前候选不同，请重新取证。")
    folder = new_attempt(args.round / f"review-{revision}")
    evidence = snapshot(args.evidence, folder, "evidence.txt")
    images = [snapshot(img, folder, f"candidate-{i}{img.suffix.lower()}")
              for i, img in enumerate(args.image, 1)]
    if plan.get("direct_art"):
        result = review_art_direction(args, plan, revision, folder, evidence, images)
    else:
        prompt = folder / "review-request.txt"
        brief = required_text(args.round / plan["brief"]["file"])
        rules = required_text(args.round / plan["rules"]["file"])
        put(prompt, rules + "\n\n" + brief + "\n\n候选提交 " + revision +
            "\n已交给 GPT 的制作指令\n" + json.dumps(plan["directives"], ensure_ascii=False) +
            "\n本次真实入口和状态记录\n" + required_text(folder / evidence["file"]) +
            '\n仅返回 JSON：{"verdict":"pass|changes|insufficient","observations":"基于所见的具体验收结论"}。'
            "只有所有指令涉及的体验证据齐备且通过时才用 pass。")
        _, result = call_gemini(args, "round-review", prompt,
            [folder / img["file"] for img in images], folder / "gemini-review.raw.json", plan["session"])
    if result.get("verdict") not in ("pass", "changes", "insufficient") or not (
        isinstance(result.get("observations"), str) and result["observations"].strip()
    ):
        raise WorkflowError("设计复审缺少有效结论。")
    if result.get("source") == "gemini_mcp":
        if head(args.project) != revision:
            raise WorkflowError("返工期间候选提交发生变化。")
        verify_paths(changes(args.project, revision), plan["allowed"])
    else:
        _, current = candidate(args)
        if current != revision:
            raise WorkflowError("复审期间候选发生变化。")
    details = {key: result[key] for key in ("verdict", "observations", "source", "directives") if key in result}
    save(folder / "result.json", {"candidate": revision, "evidence": evidence,
         "images": images, "at": now(), **details})
    return {"status": "design_" + result["verdict"], "candidate": revision, **details}


def check(args):
    _, revision = candidate(args)
    engineering_folder = latest(args.round / f"engineering-{revision}")
    review_folder = latest(args.round / f"review-{revision}")
    if not all((folder / "result.json").is_file() for folder in (engineering_folder, review_folder)):
        raise WorkflowError("当前候选最近一次测试或复审尚未完成。")
    engineering_result = load(engineering_folder / "result.json")
    review_result = load(review_folder / "result.json")
    if engineering_result["candidate"] != revision or engineering_result["exit_code"] != 0:
        raise WorkflowError("当前候选没有通过工程测试。")
    if review_result["candidate"] != revision or review_result["verdict"] != "pass":
        raise WorkflowError("当前候选没有通过设计复审。")
    for item in [review_result["evidence"], *review_result["images"]]:
        if digest(review_folder / item["file"]) != item["sha256"]:
            raise WorkflowError(f"验收证据已变化：{item['file']}")
    return {"status": "ready", "candidate": revision}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--round", type=Path, help="Directory for local handoffs, outside the project")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--windows-proxy", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").set_defaults(func=install)
    start = commands.add_parser("plan")
    start.set_defaults(func=plan)
    start.add_argument("--brief", type=Path, required=True)
    start.add_argument("--image", type=Path, action="append", required=True)
    start.add_argument("--allow", action="append", required=True)
    start.add_argument("--direct-art", choices=("interface", "world"),
                       help="Let Gemini issue scoped visual work orders")
    start.add_argument("--gameplay-lock", type=Path, help="Approved gameplay and implementation constraints")
    start.add_argument("--worker-timeout", default=150, type=int)
    start.add_argument("--worker-model")
    start.add_argument("--worker-effort", choices=("low", "medium", "high"))
    worker = commands.add_parser("build")
    worker.add_argument("--worker-model", help="Override the local Codex model for this batch")
    worker.add_argument("--worker-effort", choices=("low", "medium", "high"),
                        help="Override reasoning effort for this worker only")
    worker.set_defaults(func=build)
    test = commands.add_parser("test")
    test.add_argument("command", nargs=argparse.REMAINDER)
    test.set_defaults(func=engineering)
    visual = commands.add_parser("review")
    visual.add_argument("--candidate", required=True)
    visual.add_argument("--evidence", type=Path, required=True)
    visual.add_argument("--image", type=Path, action="append", required=True)
    visual.set_defaults(func=review)
    commands.add_parser("check").set_defaults(func=check)
    args = parser.parse_args()
    try:
        args.project = project_root(args.project)
        if args.action != "install":
            if args.round is None:
                raise WorkflowError("请提供 --round 本地交接目录。")
            args.round = args.round.resolve()
            if args.round.is_relative_to(args.project):
                raise WorkflowError("交接目录放在候选项目外。")
        result = args.func(args)
        emit(result)
        return int(args.action == "review" and result["status"] != "design_pass")
    except (WorkflowError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        emit({"status": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
