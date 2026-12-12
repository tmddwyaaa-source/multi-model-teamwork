"""Run a project-scoped Gemini design, DSH build, and candidate review."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from gemini_review import MODEL, receipt_media


BRIDGE = Path(__file__).with_name("gemini_review.py")
RULES = BRIDGE.parent.parent / "rules" / "GEMINI.md"
FRONTEND = BRIDGE.parent.parent / "references" / "upstream" / "gemini-frontend-design" / "SKILL.md"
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


def plan_record(args, filename="plan.json"):
    plan = load(args.round / filename)
    if Path(plan["project"]) != args.project:
        raise WorkflowError("这份制作指令属于另一个项目目录。")
    materials = [plan["brief"], plan["rules"], *plan["images"]]
    materials.extend(plan[key] for key in ("gameplay_lock", "frontend", "takeover_basis", "dispatch", "motion") if key in plan)
    if "acceptance" in plan:
        materials.append(plan["acceptance"])
    for item in materials:
        if digest(args.round / item["file"]) != item["sha256"]:
            raise WorkflowError(f"开工材料已变化：{item['file']}")
    return plan


def acceptance_rows(path):
    rows = load(path)
    if not isinstance(rows, list) or not rows:
        raise WorkflowError("验收清单必须是非空数组。")
    entries = {}
    for row in rows:
        item = row.get("id") if isinstance(row, dict) else None
        if not isinstance(item, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", item) or item in entries:
            raise WorkflowError("验收项需要互不重复的短 ID（小写字母开头）。")
        for field in ("requirement", "scenario"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise WorkflowError(f"{item} 缺 {field}，需要原要求和真实入口操作。")
        command = row.get("test")
        if "test" in row and (not isinstance(command, list) or not command or not all(
            isinstance(arg, str) and arg.strip() for arg in command
        )):
            raise WorkflowError(f"{item} 的 test 须是可执行程序和参数数组。")
        media = row.get("design")
        if "design" in row and media not in ("image", "frames", "video", "audio"):
            raise WorkflowError(f"{item} 的 design 须是 image、frames、video 或 audio。")
        if "experience" in row and (not isinstance(row["experience"], str) or not row["experience"].strip()):
            raise WorkflowError(f"{item} 需要写清要观察的玩家行为。")
        if not command and not media and not row.get("experience"):
            raise WorkflowError(f"{item} 缺工程、设计或体验验证。")
        entries[item] = row
    return entries


def round_acceptance(args, plan):
    record = plan.get("acceptance")
    return acceptance_rows(args.round / record["file"]) if record else {}


def acceptance_prompt(rows):
    return json.dumps([
        {key: row[key] for key in ("id", "requirement", "scenario", "design", "experience") if key in row}
        for row in rows.values()
    ], ensure_ascii=False)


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
          "resumed": response["resumed"], "media_sent": receipt_media(images)})
    return response["session_id"], payload


def call_director(args, plan, folder, prompt, images, session=None):
    from gemini_director import save_order

    is_review = prompt.name == "review-request.txt"
    role = "art-review" if is_review else "art-direction"
    log = folder / "gemini.raw.json"
    session_id, payload = call_gemini(args, role, prompt, images, log, session)
    items = payload.get("items")
    reviewed = items.values() if isinstance(items, dict) else ()
    order = None
    if not is_review and payload.get("decision") == "ready":
        order = save_order(args.project, folder, plan, payload.get("directives"))
    elif is_review and payload.get("rework") and (
        payload.get("verdict") == "changes"
        or any(isinstance(item, dict) and item.get("verdict") == "changes"
               for item in reviewed)
    ):
        order = save_order(args.project, folder, plan, payload["rework"])
    return {"session_id": session_id, "reply": json.dumps(payload, ensure_ascii=False)}, order


def director_context(args, plan):
    text = "\n\n".join(required_text(args.round / plan[field]["file"])
                         for field in ("rules", "brief", "gameplay_lock"))
    if "frontend" in plan:
        text += ("\n\n以下是 Google 官方前端设计指南。结合已锁定的玩法、美术和素材限制取用适用部分。\n"
                 + required_text(args.round / plan["frontend"]["file"]))
    if "motion" in plan:
        text += "\n\n" + required_text(args.round / plan["motion"]["file"])
    return text


def start_art_direction(args, plan):
    plan["direct_art"] = args.direct_art
    plan["gameplay_lock"] = snapshot(args.gameplay_lock, args.round, "gameplay-lock.txt")
    if args.direct_art == "interface":
        plan["frontend"] = snapshot(FRONTEND, args.round, "frontend-skill.md")
        plan["motion"] = snapshot(RULES.with_name("game-ui-motion.md"), args.round, "motion.md")
    save(args.round / "draft-plan.json", plan)
    folder = new_attempt(args.round / "design-dispatch")
    prompt = folder / "design-request.txt"
    put(prompt, director_context(args, plan) +
        "\n\n本轮验收范围\n" + acceptance_prompt(round_acceptance(args, plan)) +
        "\n\n本轮已授权美术范围：" + ", ".join(plan["allowed"]) +
        "\n只返回 JSON。若素材足够，在批准范围内决定具体美术做法，"
        '使用 {"decision":"ready","directives":[{"location":"位置","change":"具体改法","acceptance":"可见验收标准"}]}。'
        '若证据不足或需要调整锁定项，使用 {"decision":"blocked","reason":"具体缺项或需要确认的取舍"}。' )
    response, order = call_director(args, plan, folder, prompt,
        [args.round / item["file"] for item in plan["images"]])
    if order is None:
        raise WorkflowError(f"Gemini 未给出可开工的美术指令。查看 {folder / 'gemini.raw.json'}")
    save_dispatch_plan(args, plan, folder, response)
    return {"status": "work_order_ready", "base": plan["base"],
            "source": order["source"], "directives": order["directives"]}


def save_dispatch_plan(args, plan, folder, response):
    if head(args.project) != plan["base"]:
        raise WorkflowError("首张工单完成时基线提交已经变化。")
    receipt = folder / "dispatch.json"
    order = queued_order(folder, plan["base"])
    plan.update(session=response.get("session_id"), directives=order["directives"], received_at=now(),
                dispatch={"file": receipt.relative_to(args.round).as_posix(), "sha256": digest(receipt)})
    save(args.round / "plan.json", plan)


def takeover(args):
    if (args.round / "plan.json").is_file():
        raise WorkflowError("已有制作工单。使用 build，或在原会话停止后使用 build --resume。")
    plan = plan_record(args, "draft-plan.json")
    if head(args.project) != plan["base"]:
        raise WorkflowError("请在提交候选之前记录接手，基线提交必须一致。")
    folder = latest(args.round / "design-dispatch")
    raw_path = folder / "gemini.raw.json"
    raw = load(raw_path) if raw_path.is_file() else {}
    dispatch = folder / "dispatch.json"
    worker_returned = (folder / "order.json").is_file()
    if worker_returned and raw.get("session_id"):
        raise WorkflowError("工作器已交回且 Gemini 会话可续接，请检查已有候选。")
    if not args.reason.strip():
        raise WorkflowError("请记录接手原因。")
    if worker_lock(args.project).exists():
        raise WorkflowError("工作器仍有锁，请确认它停止并检查工作区后再接手。")
    approved = getattr(args, "approved_direction", None)
    if dispatch.is_file():
        order = load(dispatch)
        if not isinstance(order, dict) or order.get("source") != "gemini_reply" or order.get("base") != plan["base"]:
            raise WorkflowError("工单来源或基线不匹配。")
        basis, origin = dispatch, "gemini_reply"
    elif approved:
        basis, origin = approved, "user_approved"
        order = load(approved)
    else:
        raise WorkflowError("缺少 Gemini 首单或用户已明确批准的视觉方案。暂停待定美术，可继续独立工程任务。")
    if not isinstance(order, dict):
        raise WorkflowError("接手依据需要包含 directives 的 JSON 对象。")
    directives = validate_directives({"decision": "ready", "directives": order.get("directives")})
    plan.update(directives=directives, takeover_basis=snapshot(basis, args.round, "takeover-basis.json"),
                source="dsh_takeover", takeover_origin=origin, takeover_reason=args.reason.strip(),
                received_at=now())
    save(args.round / "plan.json", plan)
    return {"status": "dsh_takeover", "basis": origin, "worker_returned": worker_returned}


def review_art_direction(args, plan, revision, folder, evidence, images, instructions=""):
    prompt = folder / "review-request.txt"
    put(prompt, director_context(args, plan) + "\n\n候选提交 " + revision +
        "\n最初的制作判断\n" + json.dumps(plan["directives"], ensure_ascii=False) +
        "\n当前候选在实际入口的证据\n" + required_text(folder / evidence["file"]) +
        "\n若实际复审有 changes 项且可在授权范围内修正，在同一 JSON 对象增加 rework 数组，"
        '数组元素为 {"location":"位置","change":"具体改法","acceptance":"可见标准"}。'
        "证据不足记 insufficient。返工后须重新取证。" +
        (instructions or '\n最终返回 JSON：{"verdict":"pass|changes|insufficient","observations":"按证据写清结论"}。'))
    response, order = call_director(args, {**plan, "base": revision}, folder, prompt,
        [folder / item["file"] for item in images], plan.get("session"))
    dispatch = folder / "dispatch.json"
    if order or dispatch.is_file():
        return {"verdict": "changes", "observations": "Gemini 已发返工单。主控运行 build，随后重新取证。",
                "source": "gemini_reply", "directives": (order or load(dispatch))["directives"],
                "items": json.loads(response["reply"]).get("items", {})}
    content = response["reply"].strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S)
    result = json.loads(fenced.group(1) if fenced else content)
    if not isinstance(result, dict):
        raise WorkflowError("Gemini 美术复审缺少有效结论。")
    return {key: result[key] for key in ("verdict", "observations", "items") if key in result}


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
    if direct_art and not args.image:
        raise WorkflowError("美术直接派工需要实际画面，请传基线图片。")
    if direct_art and not args.gameplay_lock:
        raise WorkflowError("Gemini 美术直接派工需要 --gameplay-lock 指向已确认的玩法和约束。")
    rows = acceptance_rows(args.acceptance)
    if direct_art and not any(row.get("design") for row in rows.values()):
        raise WorkflowError("美术直接派工至少需要一条设计验收。")
    args.round.mkdir(parents=True, exist_ok=False)
    acceptance = snapshot(args.acceptance, args.round, "acceptance.json")
    brief = snapshot(args.brief, args.round, "brief.txt")
    rules = snapshot(RULES, args.round, "GEMINI.md")
    images = [snapshot(img, args.round, f"baseline-{i}{img.suffix.lower()}")
              for i, img in enumerate(args.image, 1)]
    if direct_art:
        return start_art_direction(args, {
            "project": str(args.project), "base": revision, "allowed": allowed,
            "brief": brief, "rules": rules, "images": images, "acceptance": acceptance,
        })
    prompt = args.round / "design-request.txt"
    put(prompt, required_text(args.round / rules["file"]) + "\n\n" +
        required_text(args.round / brief["file"]) + "\n\n" +
        "\n本轮验收范围\n" + acceptance_prompt(rows) + "\n" +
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
        "brief": brief, "rules": rules, "images": images, "acceptance": acceptance,
        "directives": directives, "received_at": now(),
    })
    return {"status": "design_ready", "base": revision, "directives": directives}


def worker_lock(project):
    return Path(run_git(
        project, "rev-parse", "--path-format=absolute", "--git-path", "dsh-gemini-teamwork-build.lock"
    ).strip())


def dispatch_folder(args, plan):
    revision = head(args.project)
    if revision == plan["base"]:
        return (args.round / plan["dispatch"]["file"]).parent
    folder = latest(args.round / f"review-{revision}")
    if not (folder / "dispatch.json").is_file():
        raise WorkflowError("当前候选没有待执行的 Gemini 返工单。")
    return folder


def direct_order_available(args, plan):
    return plan.get("dispatch") or (plan.get("direct_art") and head(args.project) != plan["base"])


def queued_order(folder, revision):
    order = load(folder / "dispatch.json")
    if order.get("base") != revision or order.get("source") != "gemini_reply":
        raise WorkflowError("工作器必须从工单记录的候选启动。")
    return order


def ready_plan(args):
    if not (args.round / "plan.json").exists() and (args.round / "draft-plan.json").is_file():
        draft = plan_record(args, "draft-plan.json")
        folder = latest(args.round / "design-dispatch")
        queued_order(folder, draft["base"])
        raw = folder / "gemini.raw.json"
        save_dispatch_plan(args, draft, folder, load(raw) if raw.is_file() else {})
    return plan_record(args)


def build_order(args, plan):
    if direct_order_available(args, plan):
        folder = dispatch_folder(args, plan)
        order = queued_order(folder, head(args.project))
        return folder, order, folder / "order.json"
    return args.round, plan, args.round / "build.json"


def build(args):
    """Reserve the checkout and show the persisted instructions to the current DSH session."""
    plan = ready_plan(args)
    folder, order, receipt = build_order(args, plan)
    if head(args.project) != order["base"]:
        raise WorkflowError("在工单的基线提交上登记执行。")
    lock = worker_lock(args.project)
    start = folder / "worker-start.json"
    if receipt.exists():
        raise WorkflowError("工单已交回。请检查现有结果并继续验收。")
    if (folder / "build-cancelled.json").is_file():
        raise WorkflowError("这张工单已取消。有新需求时开启新批次。")
    if args.resume:
        if read(lock).strip() != str(args.round) or load(start)["base"] != order["base"]:
            raise WorkflowError("当前工作区的执行记录与本轮工单不一致。")
    else:
        require_clean(args.project)
        try:
            put(lock, str(args.round))
        except FileExistsError as exc:
            raise WorkflowError("该工作区已有 DSH 执行记录。恢复同一张工单前先确认原会话已停止。") from exc
        try:
            save(start, {"base": order["base"], "actor": "dsh", "at": now()})
        except (OSError, ValueError):
            lock.unlink()
            raise
    return {"status": "dsh_resumed" if args.resume else "dsh_claimed",
            "actor": "dsh", "base": order["base"], "allowed": plan["allowed"],
            "directives": order["directives"],
            "brief": str(args.round / plan["brief"]["file"]),
            "gameplay_lock": str(args.round / plan["gameplay_lock"]["file"]) if "gameplay_lock" in plan else None}


def return_build(args):
    """Verify the DSH working tree and record its return before committing."""
    plan = plan_record(args)
    folder, order, receipt = build_order(args, plan)
    lock = worker_lock(args.project)
    if not lock.is_file() or read(lock).strip() != str(args.round):
        raise WorkflowError("当前工作区没有本轮待交回的执行记录。")
    if load(folder / "worker-start.json")["base"] != order["base"] or head(args.project) != order["base"]:
        raise WorkflowError("基线已经改变。请先核对当前改动，交回后再提交候选。")
    if receipt.is_file():
        result = load(receipt)
        if result["base"] != order["base"] or result["actor"] != "dsh":
            raise WorkflowError("现有交回结果与工单不一致。")
    else:
        names = changes(args.project, order["base"]) + run_git(
            args.project, "ls-files", "--others", "--exclude-standard", "-z"
        ).split("\0")
        verify_paths(names, plan["allowed"])
        names = sorted(set(filter(None, names)))
        if not names:
            raise WorkflowError("当前工作区没有要交回的改动。")
        result = {"status": "build_returned", "actor": "dsh", "base": order["base"],
                  "source": order.get("source"), "files": names, "finished_at": now()}
        save(receipt, result)
    lock.unlink()
    return result


def cancel_build(args):
    """Release an abandoned claim after confirming a clean working tree."""
    plan = plan_record(args)
    folder, order, receipt = build_order(args, plan)
    lock = worker_lock(args.project)
    if not lock.is_file() or read(lock).strip() != str(args.round):
        raise WorkflowError("当前工作区没有本轮待取消的执行记录。")
    if receipt.exists() or head(args.project) != order["base"]:
        raise WorkflowError("工单已交回或基线已变化，请先核对回执。")
    require_clean(args.project)
    cancelled = folder / "build-cancelled.json"
    if not cancelled.exists():
        save(cancelled, {"base": order["base"], "actor": "dsh", "at": now()})
    lock.unlink()
    return {"status": "dsh_cancelled", "base": order["base"]}


def candidate(args):
    plan = plan_record(args)
    if plan.get("source") == "dsh_takeover":
        if not plan.get("takeover_basis"):
            raise WorkflowError("旧接手回执缺已确认的视觉依据，请重新派工。")
    if plan.get("dispatch"):
        folder = (args.round / plan["dispatch"]["file"]).parent
        receipt = folder / "order.json"
        if not receipt.is_file() or load(receipt)["base"] != plan["base"]:
            raise WorkflowError("首单还没有执行或接手回执。")
    else:
        build_receipt = load(args.round / "build.json")
        if build_receipt["base"] != plan["base"]:
            raise WorkflowError("派工回执不属于本轮。")
    if worker_lock(args.project).exists():
        raise WorkflowError("本工作区还有待交回的 DSH 工单。")
    require_clean(args.project)
    current = head(args.project)
    if current == plan["base"] or not any(changes(args.project, plan["base"], current)):
        raise WorkflowError("主控须审查并提交实际候选改动。")
    run_git(args.project, "merge-base", "--is-ancestor", plan["base"], current)
    verify_paths(changes(args.project, plan["base"], current), plan["allowed"])
    return plan, current


def new_attempt(directory):
    directory.mkdir(exist_ok=True, parents=True)
    return Path(tempfile.mkdtemp(prefix=f"{time.time_ns():020d}-", dir=directory))


def latest(directory):
    if directory.is_dir():
        attempts = sorted(item for item in directory.iterdir() if item.is_dir())
        if attempts:
            return attempts[-1]
    raise WorkflowError("当前候选缺同版本的工程测试或 Gemini 设计复审。")


def handoff_incident(folder, stage):
    worker_failure = folder / "worker-failure.json"
    failed = load(worker_failure) if worker_failure.is_file() else None
    receipt = folder / "dispatch.json"
    dispatched = receipt.is_file()
    separate = dispatched and load(receipt).get("execution") == "separate"
    returned = (folder / "order.json").is_file()
    raw = next((path for path in (folder / "gemini.raw.json", folder / "gemini-review.raw.json")
                if path.is_file()), None)
    if failed or (dispatched and not returned and not separate):
        timed_out = failed and (failed.get("timeout") or "timed out" in failed.get("error", ""))
        if timed_out:
            detail = "DSH 工作器超时"
        elif failed:
            detail = f"DSH 执行失败（{failed.get('code', 'worker_failed')}）"
        else:
            detail = "Gemini 已发工单，DSH 工作器尚未交回"
    elif raw and not (folder / "result.json").is_file():
        report = load(raw)
        label = ("派工回合" if dispatched else "首单") if stage == "dispatch" else "复审"
        if report.get("status") == "error":
            failure = "超时" if "超时" in report.get("error", "") else "失败"
            detail = f"Gemini {label}{failure}"
            if returned:
                detail += "，DSH 工作器已交回"
            elif separate:
                detail += "，工单已保存"
        elif stage == "review":
            detail = "Gemini 已回复，当前候选缺有效复审回执"
        elif not dispatched:
            return {"stage": stage, "message": "Gemini 已回复，本轮未发工单，请查看待决项。"}
        else:
            return None
    else:
        return None
    return {"stage": stage, "message": f"⚠️ Gemini 协作异常｜{detail}"}


def order_progress(folder, active):
    if not (folder / "dispatch.json").is_file():
        return None
    for name, state, actor in (
        ("takeover.json", "taken_over", "dsh"),
        ("order.json", "returned", "dsh"),
        ("build-cancelled.json", "cancelled", "dsh"),
        ("worker-failure.json", "failed", "dsh"),
        ("worker-start.json", "claimed" if active else "interrupted", "dsh"),
        ("dispatch.json", "dispatched", "gemini"),
    ):
        path = folder / name
        if path.is_file():
            record = load(path)
            progress = {"state": state, "actor": actor, "seconds": record.get("seconds")}
            if "model" in record:
                progress["model"] = record["model"]
            if state == "taken_over":
                progress["basis"] = record.get("basis")
            if state == "failed":
                progress["code"] = record.get("code") or ("worker_timeout" if record.get("timeout") else "worker_failed")
            return progress


def collaboration_status(args):
    if not args.round.is_dir():
        raise WorkflowError("找不到本轮回执目录。")
    revision = head(args.project)
    incidents = {}
    review_items = {}
    orders = {}
    try:
        active = read(worker_lock(args.project)).strip() == str(args.round)
    except FileNotFoundError:
        active = False
    for stage, directory in (("dispatch", args.round / "design-dispatch"),
                             ("review", args.round / f"review-{revision}")):
        try:
            attempt = latest(directory)
        except WorkflowError:
            continue
        incident = handoff_incident(attempt, stage)
        if incident:
            incidents[stage] = incident["message"]
        progress = order_progress(attempt, active)
        if progress:
            orders[stage] = progress
        if stage == "review" and (attempt / "result.json").is_file():
            record = load(attempt / "result.json")
            if record.get("candidate") == revision:
                review_items = record.get("items", {})
    # Retain the last executed rework after committing its successor.
    for receipt in sorted(args.round.glob("review-*/*/order.json"),
                          key=lambda path: path.parent.name, reverse=True):
        if receipt.parent.parent.name != f"review-{revision}":
            incident = handoff_incident(receipt.parent, "review")
            if incident:
                incidents["rework"] = incident["message"]
            orders["rework"] = order_progress(receipt.parent, False)
            break
    if (args.round / "build.json").is_file():
        orders["build"] = {"state": "returned", "actor": "dsh"}
    elif (args.round / "build-cancelled.json").is_file():
        orders["build"] = {"state": "cancelled", "actor": "dsh"}
    elif (args.round / "worker-start.json").is_file():
        orders["build"] = {"state": "claimed" if active else "interrupted", "actor": "dsh"}
    plan_path = args.round / "plan.json"
    ordinary_plan = args.round / "gemini-plan.raw.json"
    if not plan_path.is_file() and "dispatch" not in incidents and ordinary_plan.is_file():
        report = load(ordinary_plan)
        if report.get("status") == "error":
            detail = "超时" if "超时" in report.get("error", "") else "失败"
            incidents["dispatch"] = f"⚠️ Gemini 协作异常｜Gemini 制作方案{detail}"
    draft = args.round / "draft-plan.json"
    plan = load(plan_path) if plan_path.is_file() else load(draft) if draft.is_file() else {}
    origin = plan.get("takeover_origin")
    pending = [item for item, row in round_acceptance(args, plan).items()
               if row.get("design") and review_items.get(item, {}).get("verdict") != "pass"]
    pending_play = [key for key, row in round_acceptance(args, plan).items()
                    if "experience" in row and not experience_passed(args.round, revision, key, row["experience"])]
    return {"status": "collaboration_status", "candidate": revision, "experience_pending": pending_play,
            "incidents": incidents, "orders": orders, "takeover_basis": origin, "design_pending": pending}


def engineering(args):
    plan, revision = candidate(args)
    rows = round_acceptance(args, plan)
    item = getattr(args, "item", None)
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    directory = args.round / f"engineering-{revision}"
    if rows:
        if command or item not in rows or not rows[item].get("test"):
            raise WorkflowError("使用 test --item ID 运行开工前固定的项目测试命令。")
        command = rows[item]["test"]
        directory /= item
    elif item:
        raise WorkflowError("旧轮次没有逐项验收清单。")
    if not command:
        raise WorkflowError("请在 -- 后提供项目的实际测试命令。")
    folder = new_attempt(directory)
    output = folder / "output.txt"
    with output.open("xb") as log:
        executable = shutil.which(command[0])
        if not executable:
            raise WorkflowError(f"找不到测试程序：{command[0]}")
        result = subprocess.run([executable, *command[1:]], cwd=args.project, stdout=log,
                                stderr=subprocess.STDOUT, timeout=args.timeout)
    _, current = candidate(args)
    if current != revision:
        raise WorkflowError("运行测试期间候选发生变化。")
    save(folder / "result.json", {"candidate": revision, "exit_code": result.returncode, "at": now(),
                                 "item": item, "command": command, "output_sha256": digest(output)})
    if result.returncode != 0:
        raise WorkflowError(f"工程测试失败，见 {folder / 'output.txt'}")
    return {"status": "engineering_pass", "candidate": revision, "item": item}


def scoped_evidence(args, folder, rows, revision):
    manifest = load(args.evidence)
    if not isinstance(manifest, dict) or manifest.get("candidate") != revision:
        raise WorkflowError("证据清单必须标明当前候选提交。")
    entries = manifest.get("items")
    if not isinstance(entries, dict) or not entries or set(entries) - rows.keys() or args.image:
        raise WorkflowError("逐项复审使用证据 JSON 中的已知设计 ID 和图片。")
    images = []
    records = {}
    for item, inputs in entries.items():
        kind = rows[item]["design"]
        if kind in ("video", "audio"):
            raise WorkflowError(f"{item} 需要原片或音轨，当前自动通道只能发图片。请按原片交接说明单独核对，本项保持待验。")
        if not isinstance(inputs, dict):
            raise WorkflowError(f"{item} 的证据须包含入口实测说明和附件。")
        note, attachments = inputs.get("observation"), inputs.get("images")
        if not isinstance(note, str) or not note.strip() or not isinstance(attachments, list) or not attachments:
            raise WorkflowError(f"{item} 缺入口实测说明或附件。")
        if kind == "frames" and len(attachments) < 2:
            raise WorkflowError(f"{item} 需要带时间的连续分镜。")
        files = []
        for attachment in attachments:
            if not isinstance(attachment, dict) or not isinstance(attachment.get("path"), str):
                raise WorkflowError(f"{item} 附件缺 path。")
            path = args.evidence.parent / attachment["path"]
            if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                raise WorkflowError(f"{item} 仅接受 PNG 或 JPEG 附件。")
            record = snapshot(path, folder, f"candidate-{len(images) + 1}{path.suffix.lower()}")
            if kind == "frames":
                stamp = attachment.get("at_seconds")
                if type(stamp) not in (int, float) or not 0 <= stamp < float("inf") or (
                    files and stamp <= files[-1]["at_seconds"]
                ):
                    raise WorkflowError(f"{item} 分镜时间须有效且递增。")
                record["at_seconds"] = stamp
            images.append(record)
            files.append(record)
        if kind == "frames" and len({record["sha256"] for record in files}) < 2:
            raise WorkflowError(f"{item} 需要不同时刻的画面。")
        records[item] = {"observation": note, "media": kind, "images": files}
    path = folder / "evidence.json"
    save(path, {"candidate": revision, "items": records})
    return {"file": path.name, "sha256": digest(path)}, images, records


def scoped_verdict(result, rows, evidence):
    returned = result.get("items", {})
    if not isinstance(returned, dict) or set(returned) - evidence.keys():
        raise WorkflowError("Gemini 的复审 ID 超出了实际送审范围。")
    items = {}
    for item in rows:
        if item not in returned:
            items[item] = {"verdict": "insufficient", "observation": "缺少同候选、同项的设计结论。"}
            continue
        row = returned[item]
        if not isinstance(row, dict) or row.get("verdict") not in ("pass", "changes", "insufficient") or not (
            isinstance(row.get("observation"), str) and row["observation"].strip()
        ):
            raise WorkflowError(f"{item} 缺逐项结论或具体观察。")
        items[item] = {key: row[key] for key in ("verdict", "observation")}
    verdicts = {row["verdict"] for row in items.values()}
    if result.get("source") == "gemini_reply":
        verdict = "changes"
    elif "changes" in verdicts:
        verdict = "changes"
    else:
        verdict = "pass" if verdicts == {"pass"} else "insufficient"
    return {**result, "items": items, "verdict": verdict,
            "observations": "；".join(f"{item} {row['verdict']}" for item, row in items.items())}


def review(args):
    plan, revision = candidate(args)
    if args.candidate != revision:
        raise WorkflowError("证据对应的提交与当前候选不同，请重新取证。")
    review_root = args.round / f"review-{revision}"
    if review_root.is_dir() and any((attempt / "dispatch.json").is_file() for attempt in review_root.iterdir()):
        raise WorkflowError("当前候选已有返工单。按单执行或有据接手，提交新候选后再复审。")
    folder = new_attempt(review_root)
    rows = {item: row for item, row in round_acceptance(args, plan).items() if row.get("design")}
    instructions = ""
    if "acceptance" in plan:
        if not rows:
            raise WorkflowError("本轮验收清单没有设计项。")
        evidence, images, reviewed = scoped_evidence(args, folder, rows, revision)
        instructions = ("\n本次设计验收目标\n" +
            acceptance_prompt({item: rows[item] for item in reviewed}) +
            '\n仅返回 JSON {"items":{"验收ID":{"verdict":"pass|changes|insufficient",'
            '"observation":"对应附件中实际看到的现象"}}}。'
            "图片按证据 JSON 中列出的全局编号发送。每项至少写一个简报未预先描述、可在附件中核对的视觉细节。"
            "每项仅对所见证据判断，证据不足用 insufficient。")
    else:
        evidence = snapshot(args.evidence, folder, "evidence.txt")
        images = [snapshot(img, folder, f"candidate-{i}{img.suffix.lower()}")
                  for i, img in enumerate(args.image, 1)]
    if plan.get("direct_art"):
        result = review_art_direction(args, plan, revision, folder, evidence, images, instructions)
    else:
        prompt = folder / "review-request.txt"
        brief = required_text(args.round / plan["brief"]["file"])
        rules = required_text(args.round / plan["rules"]["file"])
        put(prompt, rules + "\n\n" + brief + "\n\n候选提交 " + revision +
            "\n已交给 DSH 的制作指令\n" + json.dumps(plan["directives"], ensure_ascii=False) +
            "\n本次真实入口和状态记录\n" + required_text(folder / evidence["file"]) +
            (instructions or '\n仅返回 JSON：{"verdict":"pass|changes|insufficient","observations":"基于所见的具体验收结论"}。'))
        _, result = call_gemini(args, "round-review", prompt,
            [folder / img["file"] for img in images], folder / "gemini-review.raw.json", plan["session"])
        result.pop("source", None)
    if rows:
        result = scoped_verdict(result, rows, reviewed)
    if result.get("verdict") not in ("pass", "changes", "insufficient") or not (
        isinstance(result.get("observations"), str) and result["observations"].strip()
    ):
        raise WorkflowError("设计复审缺少有效结论。")
    if result.get("source") == "gemini_reply":
        if head(args.project) != revision:
            raise WorkflowError("返工期间候选提交发生变化。")
        verify_paths(changes(args.project, revision), plan["allowed"])
    else:
        _, current = candidate(args)
        if current != revision:
            raise WorkflowError("复审期间候选发生变化。")
    details = {key: result[key] for key in ("verdict", "observations", "source", "directives", "items") if key in result}
    details["media_sent"] = receipt_media(images)
    save(folder / "result.json", {"candidate": revision, "evidence": evidence,
         "images": images, "at": now(), **details})
    return {"status": "design_" + result["verdict"], "candidate": revision, **details}


def playtest(args):
    plan, revision = candidate(args)
    row = round_acceptance(args, plan).get(args.item)
    if not row or not row.get("experience"):
        raise WorkflowError("请选开工清单中声明了 experience 的项目。")
    report = load(args.evidence)
    if not isinstance(report, dict) or report.get("candidate") != revision or report.get("item") != args.item:
        raise WorkflowError("试玩记录与候选版本或验收项不符。")
    verdict = report.get("verdict")
    if verdict not in ("pass", "changes", "insufficient"):
        raise WorkflowError("试玩结论需要 pass、changes 或 insufficient。")
    for key in ("entry", "input", "baseline", "observed", "reason", "trace"):
        if not isinstance(report.get(key), str) or not report[key].strip():
            raise WorkflowError(f"试玩记录缺少 {key}。")
    trace = (args.evidence.parent / report["trace"]).resolve()
    if trace == args.evidence.resolve():
        raise WorkflowError("请附独立的操作日志、录像或试玩记录。")
    folder = new_attempt(args.round / f"playtest-{revision}" / args.item)
    evidence = snapshot(trace, folder, "trace" + trace.suffix)
    save(folder / "result.json", {"candidate": revision, "item": args.item,
         "goal": row["experience"], "report": report, "trace": evidence, "at": now()})
    return {"status": "experience_" + verdict, "candidate": revision, "item": args.item}


def experience_passed(directory, revision, item, goal):
    try:
        folder = latest(directory / f"playtest-{revision}" / item)
        record = load(folder / "result.json")
        trace = record["trace"]
        return (record["candidate"] == revision and record["item"] == item
                and record["goal"] == goal and record["report"]["verdict"] == "pass"
                and digest(folder / trace["file"]) == trace["sha256"])
    except (WorkflowError, OSError, KeyError, ValueError, TypeError):
        return False


def check(args):
    plan, revision = candidate(args)
    rows = round_acceptance(args, plan)
    if not rows:
        raise WorkflowError("旧轮次只有整轮回执。保留历史结果，新建带逐项验收清单的轮次再收口。")
    for item, row in rows.items():
        if "experience" in row and not experience_passed(args.round, revision, item, row["experience"]):
            raise WorkflowError(f"{item} 缺同版本体验通过记录或证据已变化。")
        if "test" not in row:
            continue
        try:
            folder = latest(args.round / f"engineering-{revision}" / item)
            result = load(folder / "result.json")
        except (FileNotFoundError, WorkflowError) as exc:
            raise WorkflowError(f"{item} 缺同版本工程通过回执，或最近一次测试未完成。") from exc
        if (result["candidate"], result["item"], result["command"], result["exit_code"]) != (
            revision, item, row["test"], 0
        ) or digest(folder / "output.txt") != result["output_sha256"]:
            raise WorkflowError(f"{item} 的工程验收未通过或证据已变化。")
    required_design = {item for item, row in rows.items() if "design" in row}
    if not required_design:
        return {"status": "ready", "candidate": revision}
    try:
        review_folder = latest(args.round / f"review-{revision}")
        review_result = load(review_folder / "result.json")
    except (FileNotFoundError, WorkflowError) as exc:
        raise WorkflowError("当前候选缺同版本设计回执，或最近一次复审尚未完成。") from exc
    pending = sorted(item for item in required_design
                     if review_result.get("items", {}).get(item, {}).get("verdict") != "pass")
    if review_result["candidate"] != revision or review_result["verdict"] != "pass" or pending:
        raise WorkflowError("当前候选没有通过设计复审。" + (" 待验：" + "、".join(pending) if pending else ""))
    for item in [review_result["evidence"], *review_result["images"]]:
        if digest(review_folder / item["file"]) != item["sha256"]:
            raise WorkflowError(f"验收证据已变化：{item['file']}")
    return {"status": "ready", "candidate": revision}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--round", type=Path, help="Local handoff directory, preferably .dsh-teamwork/<round> inside a Paean workspace")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--windows-proxy", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    start = commands.add_parser("plan")
    start.set_defaults(func=plan)
    start.add_argument("--brief", type=Path, required=True)
    start.add_argument("--acceptance", type=Path, required=True)
    start.add_argument("--image", type=Path, action="append", default=[])
    start.add_argument("--allow", action="append", required=True)
    start.add_argument("--direct-art", choices=("interface", "world"),
                       help="Let Gemini issue scoped visual work orders")
    start.add_argument("--gameplay-lock", type=Path, help="Approved gameplay and implementation constraints")
    worker = commands.add_parser("build", help="Claim an order for the active DSH session")
    worker.add_argument("--resume", action="store_true", help="Resume this exact previously claimed order")
    worker.set_defaults(func=build)
    commands.add_parser("return-build", help="Validate scope and return the DSH changes").set_defaults(func=return_build)
    commands.add_parser("cancel-build", help="Release an abandoned clean DSH claim").set_defaults(func=cancel_build)
    fallback = commands.add_parser("takeover")
    fallback.add_argument("--reason", required=True)
    fallback.add_argument("--approved-direction", type=Path)
    fallback.set_defaults(func=takeover)
    test = commands.add_parser("test")
    test.add_argument("--item")
    test.add_argument("command", nargs=argparse.REMAINDER)
    test.set_defaults(func=engineering)
    visual = commands.add_parser("review")
    visual.add_argument("--candidate", required=True)
    visual.add_argument("--evidence", type=Path, required=True)
    visual.add_argument("--image", type=Path, action="append", default=[])
    visual.set_defaults(func=review)
    play = commands.add_parser("playtest")
    play.add_argument("--item", required=True)
    play.add_argument("--evidence", type=Path, required=True)
    play.set_defaults(func=playtest)
    commands.add_parser("check").set_defaults(func=check)
    commands.add_parser("status").set_defaults(func=collaboration_status)
    args = parser.parse_args()
    try:
        args.project = project_root(args.project)
        if args.round is None:
            raise WorkflowError("请提供 --round 本地交接目录。")
        args.round = args.round.resolve()
        if args.round.is_relative_to(args.project):
            state = args.project / ".dsh-teamwork"
            if args.round == state or not args.round.is_relative_to(state):
                raise WorkflowError("项目内的交接目录使用 .dsh-teamwork/轮次名。")
            if args.action == "plan":
                state.mkdir(exist_ok=True)
                ignore = state / ".gitignore"
                if not ignore.exists():
                    put(ignore, "*")
                hidden = subprocess.run(["git", "-C", str(args.project), "check-ignore", "-q", "--",
                                         str(args.round / "plan.json")], check=False)
                if hidden.returncode != 0:
                    raise WorkflowError("请确认本地交接记录目录已被 Git 忽略。")
        result = args.func(args)
        emit(result)
        if args.action == "playtest":
            return int(result["status"] != "experience_pass")
        return int(args.action == "review" and result["status"] != "design_pass")
    except (WorkflowError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        emit({"status": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
