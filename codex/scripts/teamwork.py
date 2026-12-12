"""Run a project-scoped Gemini design, Codex build, and candidate review."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import re
import shutil
import subprocess
import sys
import tempfile
import time

from gemini_review import MODEL, WORKER_ENV, ReviewError, receipt_media, review as gemini_review


BRIDGE = Path(__file__).with_name("gemini_review.py")
RULES = BRIDGE.parent.parent / "rules" / "GEMINI.md"
FRONTEND = BRIDGE.parent.parent / "references" / "upstream" / "gemini-frontend-design" / "SKILL.md"
BEGIN = "<!-- multi-model-teamwork:begin -->"
END = "<!-- multi-model-teamwork:end -->"
PREVIOUS_RULE_SHA256 = {
    "b520d7be1de5915eafb096771514dc7d09bb1018d64b926e060f7c2e4fdeb36e",
    "35a1a1153cb4caa91b6b3c62e08d1143a3d31a8fd36d2edf58d716935c085896",
    "44b4e7d232aed5d8f9766324d1fde08a2013095ce3965d7fcecd2793f0248adc",
}
PROJECT_RULE = f"""{BEGIN}
## 双模型制作
- 主控先核对项目入口、已确认设计和验收目标。明确的小改直接做。用户还在找感觉时，用 $multi-model-teamwork 的方向探索，双方自由提想法，沿用户反馈推进。遇到重要而具体的分歧时再独立出稿。
- 方向形成后确认核心玩法并写入项目设计记录。美术制作沿用已确认的规则、输入和结算。需要调整玩法时，先拿证据确认取舍，再更新设计记录。
- 有具体视觉选择的界面、场景或反馈任务，准备真实基线和锁定项后用该 Skill 的 scripts/teamwork.py 美术派工。Gemini 发美术制作和返工单，主控负责隔离工作区、提交候选和工程验收。
- 通过脚本收到「工作器任务」时按任务单实现，仅修改允许范围，交回结果和自测。主控接手复验。涉及玩家行为变化时，单列体验目标并从正常入口试玩。
{END}"""


class WorkflowError(Exception):
    pass


class WorkerProcessError(WorkflowError):
    def __init__(self, log, returncode):
        super().__init__(f"Codex 工作器失败，见 {log}")
        self.returncode = returncode
        self.code = "worker_failed"
        with log.open(encoding="utf-8", errors="replace") as events:
            for line in events:
                if not line.lstrip().startswith("{"):
                    continue
                try:
                    event = json.loads(line)
                    if event.get("type") != "turn.failed":
                        continue
                    details = json.loads(event["error"]["message"])
                    code = details["error"]["code"]
                    if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", code):
                        self.code = code
                except (ValueError, AttributeError, KeyError, TypeError):
                    continue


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
        if hashlib.sha256(current).hexdigest() not in PREVIOUS_RULE_SHA256:
            raise WorkflowError("此项目的协作段已经自定义。请手动合并新版协作约定。")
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
    from gemini_director import ACP_TOOL, server_for

    server = server_for(args, folder, plan)
    receipt = folder / "dispatch.json"
    if plan.get("dispatch_via") == "reply":
        from gemini_director import work_order
        reviewing = prompt.name == "review-request.txt"
        role = "art-review" if reviewing else "art-direction"
        sid, payload = call_gemini(args, role, prompt, images, folder / "gemini.raw.json", session)
        if not reviewing:
            rows = validate_directives(payload)
        else:
            items = payload.get("items")
            changes = any(isinstance(row, dict) and row.get("verdict") == "changes"
                          for row in items.values()) if isinstance(items, dict) else payload.get("verdict") == "changes"
            rows = payload.get("rework") if changes else None
        if rows:
            work_order(folder / "job.json", {"directives": rows}, source="gemini_reply")
        return {"session_id": sid, "reply": json.dumps(payload)}, load(receipt) if receipt.is_file() else None
    request = SimpleNamespace(prompt_file=prompt, image=images, role="art-dispatch",
                              windows_proxy=args.windows_proxy, resume_session=session,
                              timeout=args.timeout)
    emit({"status": "calling", "model": MODEL, "role": "art-dispatch",
          "images": len(images), "frontend_skill": "frontend" in plan})
    start = time.monotonic()
    try:
        response = gemini_review(request, start, mcp_servers=[server], permitted_tool=ACP_TOOL,
                                 dispatch_receipt=receipt)
    except (ReviewError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        response = {"status": "error", "error": str(exc)}
        if not receipt.is_file():
            save(folder / "gemini.raw.json", {**response, "seconds": round(time.monotonic() - start, 1)})
            raise WorkflowError(f"Gemini 美术指挥回合未完整返回，查看 {folder}") from exc
    response["seconds"] = round(time.monotonic() - start, 1)
    save(folder / "gemini.raw.json", response)
    emit({"status": "dispatched" if receipt.is_file() else "received", "model": MODEL,
          "seconds": response["seconds"], "resumed": response.get("resumed"),
          "media_sent": response.get("media_sent")})
    return response, load(receipt) if receipt.is_file() else None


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
    plan["dispatch_via"] = getattr(args, "dispatch_via", "mcp")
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
        ("\n只返回 JSON。若素材足够，在批准范围内决定具体美术做法，"
        '使用 {"decision":"ready","directives":[{"location":"位置","change":"具体改法","acceptance":"可见验收标准"}]}。'
        '若证据不足或需要调整锁定项，使用 {"decision":"blocked","reason":"具体缺项或需要确认的取舍"}。'
        if plan["dispatch_via"] == "reply" else
        "\n确认素材足以做具体决定后，直接调用 dispatch_codex 发第一张美术工单。"
        "工单包含位置、改法和通过条件。除 dispatch_codex 外不要调用任何工具。若素材不足或者需要改动已锁定规则，说明要补什么，暂停派工。"
        "工单存档即结束这一阶段。Codex 主控另行启动工作器。"))
    response, order = call_director(args, plan, folder, prompt,
        [args.round / item["file"] for item in plan["images"]])
    if order is None:
        raise WorkflowError(f"Gemini 没有完成派工。查看 {folder / 'gemini.raw.json'}")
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
        plan = plan_record(args)
        if not direct_order_available(args, plan):
            raise WorkflowError("本轮已有正式计划，接手前先核对已有回执。")
        folder = dispatch_folder(args, plan)
        if not (folder / "worker-start.json").is_file() or (folder / "order.json").is_file():
            raise WorkflowError("请先执行工单，已有正常回执时直接核对候选。")
        if worker_lock(args.project).exists():
            raise WorkflowError("工作器仍有锁，请确认它停止并检查工作区后再接手。")
        if not args.reason.strip():
            raise WorkflowError("请记录接手原因。")
        order = queued_order(folder, head(args.project))
        save(folder / "takeover.json", {"source": "codex_takeover", "basis": order["source"], "base": order["base"],
                                       "reason": args.reason.strip(), "at": now()})
        return {"status": "codex_takeover", "basis": order["source"], "directives": order["directives"]}
    plan = plan_record(args, "draft-plan.json")
    if head(args.project) != plan["base"]:
        raise WorkflowError("请在提交候选之前记录接手，基线提交必须一致。")
    folder = latest(args.round / "design-dispatch")
    raw = load(folder / "gemini.raw.json")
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
        if not isinstance(order, dict) or order.get("source") not in ("gemini_mcp", "gemini_reply") or order.get("base") != plan["base"]:
            raise WorkflowError("工单来源或基线不匹配。")
        basis, origin = dispatch, order["source"]
    elif approved:
        basis, origin = approved, "user_approved"
        order = load(approved)
    else:
        raise WorkflowError("缺少 Gemini 首单或用户已明确批准的视觉方案。暂停待定美术，可继续独立工程任务。")
    if not isinstance(order, dict):
        raise WorkflowError("接手依据需要包含 directives 的 JSON 对象。")
    directives = validate_directives({"decision": "ready", "directives": order.get("directives")})
    plan.update(directives=directives, takeover_basis=snapshot(basis, args.round, "takeover-basis.json"),
                source="codex_takeover", takeover_origin=origin, takeover_reason=args.reason.strip(),
                received_at=now())
    save(args.round / "plan.json", plan)
    return {"status": "codex_takeover", "basis": origin, "worker_returned": worker_returned}


def review_art_direction(args, plan, revision, folder, evidence, images, instructions=""):
    prompt = folder / "review-request.txt"
    put(prompt, director_context(args, plan) + "\n\n候选提交 " + revision +
        "\n最初的制作判断\n" + json.dumps(plan["directives"], ensure_ascii=False) +
        "\n当前候选在实际入口的证据\n" + required_text(folder / evidence["file"]) +
        ("\n若实际复审有 changes 项且可在授权范围内修正，在同一 JSON 对象增加 rework 数组，"
        '数组元素为 {"location":"位置","change":"具体改法","acceptance":"可见标准"}。'
        "证据不足记 insufficient。返工后须重新取证。"
        if plan.get("dispatch_via") == "reply" else
        "\n若存在具体的美术偏差且可在授权范围内修复，调用 dispatch_codex 直接发返工单。"
        "返工后须重新取证；若材料不足或需要改已定玩法，说明缺口并保持待验。") +
        (instructions or '\n最终返回 JSON：{"verdict":"pass|changes|insufficient","observations":"按证据写清结论"}。'))
    response, order = call_director(args, {**plan, "base": revision}, folder, prompt,
        [folder / item["file"] for item in images], plan.get("session"))
    dispatch = folder / "dispatch.json"
    if order or dispatch.is_file():
        return {"verdict": "changes", "observations": "Gemini 已发返工单。主控运行 build，随后重新取证。",
                "source": "gemini_reply" if plan.get("dispatch_via") == "reply" else "gemini_mcp",
                "directives": (order or load(dispatch))["directives"]}
    content = response["reply"].strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S)
    result = json.loads(fenced.group(1) if fenced else content)
    if not isinstance(result, dict):
        raise WorkflowError("Gemini 美术复审缺少有效结论。")
    # Dispatch provenance comes from the saved receipt, never from model prose.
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
            "worker_timeout": args.worker_timeout,
            "worker_model": args.worker_model, "worker_effort": args.worker_effort,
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
        project, "rev-parse", "--path-format=absolute", "--git-path", "teamwork-build.lock"
    ).strip())


def dispatch_folder(args, plan):
    revision = head(args.project)
    if revision == plan["base"]:
        return (args.round / plan["dispatch"]["file"]).parent
    return latest(args.round / f"review-{revision}")


def direct_order_available(args, plan):
    return plan.get("dispatch") or (plan.get("direct_art") and head(args.project) != plan["base"])


def queued_order(folder, revision):
    order = load(folder / "dispatch.json")
    if order.get("base") != revision or order.get("source") not in ("gemini_mcp", "gemini_reply"):
        raise WorkflowError("工作器必须从工单记录的候选启动。")
    return order


def run_dispatched_worker(args, plan):
    folder = dispatch_folder(args, plan)
    order = queued_order(folder, head(args.project))
    if order.get("execution") != "separate":
        raise WorkflowError("旧版工单需要先查看已有工作器回执和实际差异。")
    if any((folder / name).exists() for name in ("worker-start.json", "order.json", "takeover.json")):
        raise WorkflowError("这张工单已执行过。请检查回执和工作区，避免重复执行。")
    require_clean(args.project)
    limit = plan["worker_timeout"]
    args.worker_model = args.worker_model or plan.get("worker_model")
    args.worker_effort = args.worker_effort or plan.get("worker_effort")
    save(folder / "worker-start.json", {"base": order["base"], "timeout": limit,
                                      "model": args.worker_model, "at": now()})
    emit({"status": "worker_running", "actor": "codex", "timeout": limit, "model": args.worker_model})
    start = time.monotonic()
    try:
        result = run_worker(args, {**plan, "base": order["base"], "directives": order["directives"]},
                            folder=folder, timeout=limit)
    except (WorkflowError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        timed_out = isinstance(exc, subprocess.TimeoutExpired)
        code = "worker_timeout" if timed_out else getattr(exc, "code", "worker_failed")
        save(folder / "worker-failure.json", {"status": "worker_failed", "error": str(exc), "at": now(),
             "timeout": timed_out, "seconds": round(time.monotonic() - start, 1), "code": code,
             "model": args.worker_model, "exit_code": getattr(exc, "returncode", None)})
        if timed_out:
            raise WorkflowError("GPT 工作器超时。") from exc
        raise WorkflowError(f"GPT 工作器失败（{code}），查看 {folder}。") from exc
    result.update(source=order["source"], base=order["base"], model=args.worker_model,
                  seconds=round(time.monotonic() - start, 1))
    save(folder / "order.json", result)
    return result


def build(args):
    if not (args.round / "plan.json").exists() and (args.round / "draft-plan.json").is_file():
        draft = plan_record(args, "draft-plan.json")
        folder = latest(args.round / "design-dispatch")
        order = queued_order(folder, draft["base"])
        if order.get("execution") != "separate":
            raise WorkflowError("旧工单请检查工作区后走接手流程。")
        raw = folder / "gemini.raw.json"
        save_dispatch_plan(args, draft, folder, load(raw) if raw.is_file() else {})
    plan = plan_record(args)
    separate = direct_order_available(args, plan)
    if plan.get("source") == "codex_takeover" and not separate:
        raise WorkflowError("本轮已记为主控接手，直接检查候选改动并取证。")
    lock = worker_lock(args.project)
    try:
        put(lock, str(args.round))
    except FileExistsError as exc:
        raise WorkflowError("该候选目录已有工作器锁。退出异常时，先确认旧工作器已停止再检查该锁。") from exc
    try:
        if separate:
            return run_dispatched_worker(args, plan)
        return run_worker(args, plan)
    finally:
        lock.unlink()


def run_worker(args, plan, *, folder=None, timeout=None):
    require_clean(args.project)
    if head(args.project) != plan["base"]:
        raise WorkflowError("工作器必须从已评审的基线开工。")
    executable = shutil.which("codex")
    if not executable:
        raise WorkflowError("找不到已登录的 Codex CLI。")
    task = (
        "工作器任务（执行者工单），已由主控派发。现在直接查看允许文件、实施下列改动、做最小自测、交回。"
        "无需读取或运行 multi-model-teamwork，不要再调用 Gemini、创建批次、安排其他工作器或重复设计。"
        "项目约定照常生效。主控负责调度、整体验收、提交和发布。\n\n"
        "允许修改的文件或目录\n" + "\n".join(plan["allowed"]) + "\n\n"
        "已确认的制作指令\n" + json.dumps(plan["directives"], ensure_ascii=False, indent=2) + "\n\n"
        "项目背景（供实施参考）\n" + required_text(args.round / plan["brief"]["file"])
    )
    if "gameplay_lock" in plan:
        task += ("\n\n已锁定的玩法与工程边界\n"
                 + required_text(args.round / plan["gameplay_lock"]["file"])
                 + "\n只改画面与表现，保留规则、数值、输入判定和结算。")
    if folder is None and (args.round / "build.json").exists():
        raise WorkflowError("本轮工作器已交回。主控可在复审后继续修订候选。")
    attempt = new_attempt((folder or args.round) / "build")
    put(attempt / "worker-task.txt", task)
    command = [executable, "exec", "--ephemeral", "--json", "--sandbox", "workspace-write"]
    if args.worker_model:
        command.extend(["--model", args.worker_model])
    if args.worker_effort:
        command.extend(["--config", f'model_reasoning_effort="{args.worker_effort}"'])
    events = attempt / "worker-events.jsonl"
    with events.open("xb") as log:
        result = subprocess.run(
            [*command, "-"],
            cwd=args.project, input=task.encode("utf-8"), stdout=log, stderr=subprocess.STDOUT,
            timeout=args.timeout if timeout is None else timeout,
            env={**os.environ, WORKER_ENV: "1"},
        )
    if result.returncode:
        raise WorkerProcessError(events, result.returncode)
    if head(args.project) != plan["base"]:
        raise WorkflowError("工作器改变了提交。主控需检查该工作目录。")
    names = changes(args.project, plan["base"]) + run_git(
        args.project, "ls-files", "--others", "--exclude-standard", "-z"
    ).split("\0")
    verify_paths(names, plan["allowed"])
    if not any(names):
        raise WorkflowError("工作器没有交回文件改动。")
    if folder is None:
        save(args.round / "build.json", {"base": plan["base"], "finished_at": now()})
    return {"status": "build_returned", "files": sorted(set(filter(None, names)))}


def candidate(args):
    plan = plan_record(args)
    if plan.get("source") == "codex_takeover":
        if not plan.get("takeover_basis"):
            raise WorkflowError("旧接手回执缺已确认的视觉依据，请重新派工。")
    elif plan.get("dispatch"):
        folder = (args.round / plan["dispatch"]["file"]).parent
        receipt = folder / "order.json"
        if not receipt.is_file():
            receipt = folder / "takeover.json"
        if not receipt.is_file() or load(receipt)["base"] != plan["base"]:
            raise WorkflowError("首单还没有执行或接手回执。")
    else:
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
            detail = "GPT 工作器超时"
        elif failed:
            detail = f"GPT 工作器失败（{failed.get('code', 'worker_failed')}）"
        else:
            detail = "Gemini 已发工单，GPT 工作器尚未交回"
    elif raw and not (folder / "result.json").is_file():
        report = load(raw)
        label = ("派工回合" if dispatched else "首单") if stage == "dispatch" else "复审"
        if report.get("status") == "error":
            failure = "超时" if "超时" in report.get("error", "") else "失败"
            detail = f"Gemini {label}{failure}"
            if returned:
                detail += "，GPT 工作器已交回"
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
        ("takeover.json", "taken_over", "codex"),
        ("order.json", "returned", "codex"),
        ("worker-failure.json", "failed", "codex"),
        ("worker-start.json", "running" if active else "interrupted", "codex"),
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
    # Retain a rework incident that required takeover even after committing the next candidate.
    for receipt in sorted(args.round.glob("review-*/*/takeover.json"),
                          key=lambda path: path.parent.name, reverse=True):
        if receipt.parent.parent.name != f"review-{revision}":
            incident = handoff_incident(receipt.parent, "review")
            if incident:
                incidents["rework"] = incident["message"]
            orders["rework"] = order_progress(receipt.parent, False)
            break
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
    if result.get("source") in ("gemini_mcp", "gemini_reply"):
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
            "\n已交给 GPT 的制作指令\n" + json.dumps(plan["directives"], ensure_ascii=False) +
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
    if result.get("source") in ("gemini_mcp", "gemini_reply"):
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
    parser.add_argument("--round", type=Path, help="Directory for local handoffs, outside the project")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--windows-proxy", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").set_defaults(func=install)
    start = commands.add_parser("plan")
    start.set_defaults(func=plan)
    start.add_argument("--brief", type=Path, required=True)
    start.add_argument("--acceptance", type=Path, required=True)
    start.add_argument("--image", type=Path, action="append", required=True)
    start.add_argument("--allow", action="append", required=True)
    start.add_argument("--dispatch-via", choices=("reply", "mcp"), default="reply",
                       help="Gemini visual order transport, fixed for this round")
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
        if os.getenv(WORKER_ENV) == "1":
            raise WorkflowError("当前是已派单的执行者。按收到的工单直接实现，主控负责协作命令。")
        args.project = project_root(args.project)
        if args.action != "install":
            if args.round is None:
                raise WorkflowError("请提供 --round 本地交接目录。")
            args.round = args.round.resolve()
            if args.round.is_relative_to(args.project):
                raise WorkflowError("交接目录放在候选项目外。")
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
