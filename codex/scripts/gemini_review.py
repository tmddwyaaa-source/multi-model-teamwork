"""Send one text or image review to the signed-in Antigravity CLI over ACP."""
import argparse
import base64
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time

MODEL = "gemini-4-neon-high"
MIME_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
IMAGE_LIMIT = 12 * 1024 * 1024
ROLE = (
    "你是本次游戏评审的美术与玩法顾问。只依据本消息中的需求和图片回答，"
    "无需调用工具或执行改动。区分能从画面确认的问题和需要实玩的假设。"
    "对每个主要问题给出位置、原因、最小改法和验收方式。用中文简洁回答。"
)


ROLE_PROMPTS = {
    "art-dispatch": (
        "你负责本批已经授权的具体游戏美术制作决策。"
        "唯一允许调用的工具是 dispatch_codex。直接使用传入的文字与图片；浏览、读文件、搜索和其他工具都不在本次任务范围。派工通过工具提交。"
        "保留已定玩法、操作语义、素材约束及工程范围。使用收到的素材判断当前范围。"
        "证据不足或需要改变锁定内容时，把缺项或取舍直接写出来。"
    ),
    "review": ROLE,
    "round-plan": (
        "你是本轮游戏的玩法和美术制作负责人。基于用户原话、已锁定的设计和 Codex 核实的现状，"
        "给出本轮设计方向、优先级、分批顺序、首批可派的制作任务和验收。"
        "每项给出目标玩家体验、产物、依赖、设计限制和能观察的通过条件。"
        "列出当前不做的事项及需要用户拍板的取舍。尊重已经确认的方向。"
        "建议如何实现时把技术推断标为待核实。只用提供的材料，用中文回答，不调用工具。"
    ),
    "round-review": (
        "你是负责本轮游戏玩法和美术的制作负责人。依据这个会话已定指令、"
        "当前候选版本及 Codex 提供的证据，逐项核对实际做成什么。"
        "给出明确决定：继续既定批次、退回具体任务、调整后续优先级、设计验收通过，或证据不足。"
        "写明所针对的任务和版本、依据、未通过或欠缺的证据，以及下一批可派的任务和验收条件。"
        "有前后图、分镜、操作或事件时按标注的顺序看。由 Codex 验证功能和实玩事实，"
        "不要把对画面的判断写成操控结果，也不要改动用户已锁定的设计。用中文回答，不调用工具。"
    ),
    "art-direction": (
        "你是这款游戏的主美，由 Codex 按你的方案制作。根据玩家目标、已定限制和可用参考，"
        "确定一个可实现的视觉方向。按重要性写出画面层级、布局、配色或素材处理、交互反馈，"
        "只列影响这个场景的项。要求明确到对象、位置、优先级和可见验收标准。"
        "说明允许调整的范围和必须保留的设计。有参考图就指明借鉴哪部分；没有图可直接出方向。"
        "仅使用简报和传入的图片，直接用中文回复，不调用工具。"
    ),
    "art-review": (
        "你是负责此画面的游戏主美。对照简报中的已定视觉方案与截图验收。"
        "说明哪些可见要求已实现、哪里还走样，并给 Codex 最优先的修改指令。"
        "明确修改对象、位置、预期效果和复核标准；有前后图时按标注顺序比较。"
        "画面已经达到要求时直接说明。对交互与实玩只提出待验证项。"
        "仅使用简报和传入的图片，直接用中文回复，不调用工具。"
    ),
    "design": (
        "你是这款游戏的玩法设计搭档。根据玩家目标和已定限制交付可实施的玩法方案。"
        "说清玩家要做什么、规则怎么触发、反馈是什么、要保留哪些约束，以及如何做最小实玩验证。"
        "若有能显著改善体验的不同想法，另列并说明会改变什么。"
        "有截图就按需参考，纯文字需求直接出方案。只根据提供的材料，用中文简洁回答，不调用工具。"
    ),
    "play-review": (
        "你是负责该玩法的游戏设计师。对照已确认的玩法规则、Codex 提供的实际操作记录、"
        "测试结果和可用截图复审。逐项说明符合的规则、观察到的偏差、影响和可实施的修正指令。"
        "区分材料已证明的事和仍需实玩的假设，明确证据缺口。"
        "资料只能证明部分规则时，指出对应缺项。用中文简洁回答，不调用工具。"
    ),
    "polish": (
        "你负责润色 Codex 的草案。用自然清晰的中文重写，保持原有目标、规则、数值、范围、限制、"
        "承诺和未决事项，歧义保留并标明。先交可直接采用的润色稿。"
        "有不同的玩法、美术或交互想法时，另列为备选并说明它会改变什么及原因。"
        "只根据提供的材料回答，不调用工具。"
    ),
    "discover": (
        "和用户一起聊游戏。沿着他刚才的感受自由联想，接住他想继续聊的部分。"
        "一个画面、疑问、不同看法或具体玩法都可以。按你自己的方式说。只用收到的材料，中文回答，不调用工具。"
    ),
    "explore": (
        "依据用户原话和收到的材料独立思考，按你自己的方式表达。可以挑战前提或提出全新方向。"
        "尊重已确认的限制，分清观察和猜测。中文回答，不调用工具。"
    ),
}


class ReviewError(Exception):
    pass


WORKER_ENV = "MULTI_MODEL_TEAMWORK_WORKER"


class Acp:
    def __init__(self, process, deadline, *, permitted_tool=None):
        self.process = process
        self.deadline = deadline
        self.permitted_tool = permitted_tool
        self.inbox = queue.Queue()
        self.next_id = 0
        self.chunks = []
        threading.Thread(target=self.read_messages, daemon=True).start()

    def read_messages(self):
        try:
            for line in self.process.stdout:
                self.inbox.put(json.loads(line))
        except (ValueError, OSError) as exc:
            self.inbox.put(exc)
        finally:
            self.inbox.put(None)

    def send(self, **message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def call(self, method, *, stop_at_receipt=None, **params):
        self.next_id += 1
        request_id = self.next_id
        self.send(id=request_id, method=method, params=params)
        while True:
            if stop_at_receipt and stop_at_receipt.is_file():
                return {"dispatch_saved": True}
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise ReviewError(f"等待 Gemini 超时（{method}）。")
            try:
                message = self.inbox.get(timeout=min(remaining, 0.2) if stop_at_receipt else remaining)
            except queue.Empty:
                continue
            if message is None or isinstance(message, Exception):
                raise ReviewError(f"Gemini CLI 提前结束或返回无效消息（{method}）。请先用 agy 检查登录和网络。")
            if message.get("method"):
                self.handle_agent_message(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                detail = message["error"].get("message", "未知错误")
                detail = re.sub(r"https?://\S+", "[链接已隐藏]", detail)
                raise ReviewError(f"{method}: {detail}")
            return message.get("result") or {}

    def allows_tool(self, call):
        if not self.permitted_tool or not isinstance(call, dict):
            return False
        if call.get("name") == self.permitted_tool:
            return True
        # Newer clients wrap the exact server/tool identity in a generic event.
        raw = call.get("rawInput")
        return (call.get("name") == "call_mcp_tool"
                and self.permitted_tool == "mcp_teamwork_dispatch_codex"
                and isinstance(raw, dict)
                and raw.get("ServerName") == "teamwork"
                and raw.get("ToolName") == "dispatch_codex")

    def handle_agent_message(self, message):
        method = message["method"]
        if "id" in message:
            if method == "session/request_permission":
                params = message["params"]
                if self.allows_tool(params.get("toolCall")):
                    option = next((entry["optionId"] for entry in params["options"]
                                   if entry["kind"] == "allow_once"), None)
                    if option:
                        self.send(id=message["id"], result={"outcome": {"outcome": "selected", "optionId": option}})
                        return
                self.send(id=message["id"], result={"outcome": {"outcome": "cancelled"}})
            else:
                self.send(id=message["id"], error={"code": -32601, "message": "Unavailable in review"})
            raise ReviewError("Gemini 请求了评审范围外的工具或交互，本次评审已停止。")
        if method != "session/update":
            return
        update = message["params"]["update"]
        kind = update.get("sessionUpdate")
        if kind == "tool_call" and not self.allows_tool(update):
            raise ReviewError(f"Gemini 尝试调用范围外工具（{update.get('name') or update.get('kind', 'unknown')}），本次评审已停止。")
        if kind == "agent_message_chunk":
            content = update.get("content", {})
            if content.get("type") == "text":
                self.chunks.append(content["text"])


def receipt_media(images):
    return {"channel": "acp", "image_attachments": len(images), "video": False, "audio": False}


def prompt_blocks(prompt_path, image_paths, role="review"):
    brief = prompt_path.read_text(encoding="utf-8-sig").strip()
    if not brief:
        raise ReviewError("评审说明为空。")
    blocks = [{"type": "text", "text": f"{ROLE_PROMPTS[role]}\n\n{brief}"}]
    if role in ("art-direction", "art-review", "art-dispatch"):
        guide = Path(__file__).resolve().parents[1] / "rules" / "game-ui-motion.md"
        if guide.is_file() and "## 游戏控件与场景" not in brief:
            blocks[0]["text"] = guide.read_text(encoding="utf-8") + "\n" + blocks[0]["text"]
    total = 0
    for path in image_paths:
        mime_type = MIME_TYPES.get(path.suffix.lower())
        if not mime_type:
            raise ReviewError(f"请将 {path.name} 转为 PNG 或 JPEG。")
        total += path.stat().st_size
        if total > IMAGE_LIMIT:
            raise ReviewError("PNG/JPEG 图片总量超过 12 MiB，请压缩后重试。")
        data = path.read_bytes()
        valid = data.startswith(b"\x89PNG\r\n\x1a\n") if mime_type == "image/png" else data.startswith(b"\xff\xd8\xff")
        if not valid:
            raise ReviewError(f"图片格式与扩展名不一致：{path.name}")
        blocks.append({"type": "text", "text": f"图 {len(blocks) // 2 + 1} 紧接在本行之后。"})
        blocks.append({"type": "image", "mimeType": mime_type, "data": base64.b64encode(data).decode("ascii")})
    return blocks


def cli_command(use_windows_proxy):
    if use_windows_proxy:
        if os.name != "nt":
            raise ReviewError("--windows-proxy 仅适用于 Windows。")
        launcher = os.environ.get("AGY_WINDOWS_PROXY")
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not launcher or not Path(launcher).is_file() or not powershell:
            raise ReviewError("请设置 AGY_WINDOWS_PROXY 指向可用的 PowerShell 代理启动脚本。")
        return [powershell, "-NoProfile", "-File", str(Path(launcher).resolve()), "acp", "--sandbox"]
    cli = os.environ.get("AGY_EXE") or shutil.which("agy")
    if not cli:
        local_app_data = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
        if local_app_data:
            default = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        else:
            default = Path.home() / ".local" / "bin" / "agy"
        if default.is_file():
            cli = default
    if not cli:
        raise ReviewError("找不到 agy，请按官方说明安装，或设置 AGY_EXE 为可执行文件的绝对路径。")
    return [str(Path(cli).expanduser().resolve()), "acp", "--sandbox"]


def review(args, started, *, mcp_servers=None, permitted_tool=None, dispatch_receipt=None):
    if os.getenv(WORKER_ENV) == "1":
        raise ReviewError("当前是已派单的执行者。Gemini 调用由主控负责。")
    if args.resume_session is not None and not args.resume_session.strip():
        raise ReviewError("续接会话时必须提供上一轮返回的 session_id。")
    blocks = prompt_blocks(args.prompt_file, args.image, args.role)
    command = cli_command(args.windows_proxy)
    with tempfile.TemporaryDirectory(prefix="gemini-review-", ignore_cleanup_errors=True) as directory:
        with subprocess.Popen(
            command, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", errors="strict",
        ) as process:
            try:
                acp = Acp(process, started + args.timeout, permitted_tool=permitted_tool)
                capabilities = acp.call("initialize", protocolVersion=1, clientCapabilities={})
                if capabilities.get("protocolVersion") != 1:
                    raise ReviewError("当前 agy 的 ACP 协议版本与此 Skill 不兼容。")
                accepts_images = capabilities.get("agentCapabilities", {}).get("promptCapabilities", {}).get("image")
                if args.image and not accepts_images:
                    raise ReviewError("当前 ACP 未声明图片支持。")
                session_id = args.resume_session
                if session_id:
                    if "resume" not in capabilities.get("agentCapabilities", {}).get("sessionCapabilities", {}):
                        raise ReviewError("当前 agy 不支持续接会话。")
                    session = acp.call("session/resume", sessionId=session_id, cwd=directory, mcpServers=mcp_servers or [])
                    if session.get("sessionId", session_id) != session_id:
                        raise ReviewError("Gemini 返回了不同的会话，本次未送审。")
                else:
                    session = acp.call("session/new", cwd=directory, mcpServers=mcp_servers or [])
                    session_id = session["sessionId"]
                modes = session.get("modes", {})
                desired_mode = "default" if permitted_tool else "plan"
                if modes.get("currentModeId") != desired_mode:
                    acp.call("session/set_mode", sessionId=session_id, modeId=desired_mode)
                if session.get("models", {}).get("currentModelId") != MODEL:
                    result = acp.call("session/set_config_option", sessionId=session_id, configId="model", value=MODEL)
                    options = {item["id"]: item.get("currentValue") for item in result.get("configOptions", [])}
                    if options.get("model") != "gemini-4-neon" or options.get("thought_level") != "high":
                        raise ReviewError("未能确认 Gemini 4 Neon High 已选中。")
                turn = acp.call("session/prompt", sessionId=session_id, prompt=blocks,
                                stop_at_receipt=dispatch_receipt)
                if turn.get("dispatch_saved"):
                    return {"dispatch_saved": True, "session_id": session_id, "resumed": bool(args.resume_session),
                            "media_sent": receipt_media(args.image)}
                reply = "".join(acp.chunks).strip()
                if turn.get("stopReason") != "end_turn" or not reply:
                    raise ReviewError(f"Gemini 未完成评审（{turn.get('stopReason', '无结束状态')}）。")
                result = {"reply": reply, "session_id": session_id, "resumed": bool(args.resume_session),
                          "media_sent": receipt_media(args.image)}
                if isinstance(turn.get("usage"), dict):
                    result["usage"] = turn["usage"]
                return result
            finally:
                if process.poll() is None:
                    if os.name == "nt" and args.windows_proxy:
                        # The launcher owns the CLI child and its inherited pipes.
                        try:
                            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                    if process.poll() is None:
                        process.kill()
                    process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=ROLE_PROMPTS, default="review", help="Gemini task role")
    parser.add_argument("--prompt-file", type=Path, required=True, help="UTF-8 review brief")
    parser.add_argument("--image", type=Path, action="append", default=[], help="PNG/JPEG path (repeatable)")
    parser.add_argument("--windows-proxy", action="store_true", help="Use the existing Windows proxy launcher")
    parser.add_argument("--resume-session", help="Continue a previous Gemini session ID")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds to wait for ACP")
    args = parser.parse_args()
    started = time.monotonic()
    report = {"model": MODEL, "role": args.role, "images": len(args.image)}
    try:
        report.update(status="success", **review(args, started))
    except (ReviewError, OSError, KeyError, UnicodeError) as exc:
        report.update(status="error", error=str(exc))
    report["seconds"] = round(time.monotonic() - started, 1)
    print(json.dumps(report, ensure_ascii=True))
    return int(report["status"] != "success")


if __name__ == "__main__":
    raise SystemExit(main())
