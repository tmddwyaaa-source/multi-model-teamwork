"""Prepare a shared video brief and check two independent draft receipts."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re

VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".avi"}
SEGMENTS = ("beginning", "middle", "end")

PROMPT = """
请独立分析与本简报一起提供的原始材料。按片头、中段、片尾各给一个
未写在简报里的可辨认画面细节和从视频开头算起的时间（秒）。
若要分析声音，另外给出一个听到的具体声音及时间。请说明接收方式：
video 为视频附件，local_video 为直接从原文件读出画面，frames 为只收到分镜，
none 为未获得画面。按实际写，来源不足时不猜。内容应先提炼可迁移的
设计规律，再给出自己的方案及一个可执行的实玩验收。遵守用户锁定项。
涉及片外参考时，说明它和原片的区别与可借鉴的做法。

请返回 JSON。没有观察时提供空列表：
{
  "input_mode": "video | local_video | frames | none",
  "observations": [
    {"segment": "beginning", "seconds": 0.0, "detail": "具体画面"},
    {"segment": "middle", "seconds": 0.0, "detail": "具体画面"},
    {"segment": "end", "seconds": 0.0, "detail": "具体画面"}
  ],
  "audio": null,
  "proposal": "独立方案及理由",
  "playtest": "最小实玩验收"
}
听到声音时，audio 改为 {"seconds": 0.0, "detail": "具体声音"}。示例时间请换成实测值。
""".strip()


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def prepare(args):
    video = args.video.resolve(strict=True)
    if not video.is_file() or video.suffix.lower() not in VIDEO_SUFFIXES or not video.stat().st_size:
        raise ValueError("请提供非空的原始 MP4、MOV、WebM 或 AVI 文件。")
    brief = args.brief.read_text(encoding="utf-8-sig").strip()
    if not brief:
        raise ValueError("原始简报不能为空。")
    source_hash = digest(video)
    prompt = (
        f"原始材料：{video.name}。请使用同一份原文件，按简报中的任务分析。"
        f"本轮{'需' if args.audio_required else '无需'}以音轨作为通过依据。\n\n"
        f"{brief}\n\n{PROMPT}\n"
    )
    args.out.mkdir(parents=True, exist_ok=False)
    prompt_path = args.out / "shared-prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    source = {
        "video": str(video), "sha256": source_hash, "audio_required": args.audio_required,
        "prompt_sha256": digest(prompt_path),
    }
    (args.out / "source.json").write_text(json.dumps(source, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "packet_ready", "prompt": str(prompt_path.resolve()), "source_sha256": source_hash}


def read_reply(path):
    raw = path.read_text(encoding="utf-8-sig").strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*([\s\S]*?)\s*\x60{3}", raw)
    result = json.loads(fenced.group(1) if fenced else raw)
    if not isinstance(result, dict):
        raise ValueError("分析稿需要是 JSON 对象。")
    return result


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def observation(row):
    if not isinstance(row, dict) or not nonempty(row.get("detail")):
        return False
    time = row.get("seconds")
    return type(time) in (int, float) and math.isfinite(time) and time >= 0


def check_reply(reply, modes, audio_required):
    mode = reply.get("input_mode")
    if not isinstance(mode, str) or mode not in modes:
        raise ValueError(f"收到的材料不足以核对原片：{reply.get('input_mode')!r}。")
    rows = reply.get("observations")
    if not isinstance(rows, list) or len(rows) != len(SEGMENTS) or not all(map(observation, rows)):
        raise ValueError("需要片头、中段、片尾的具体画面细节及时间。")
    times = [row["seconds"] for row in rows]
    if tuple(row.get("segment") for row in rows) != SEGMENTS or not times[0] < times[1] < times[2]:
        raise ValueError("三段观察必须按片头、中段、片尾顺序，且时间递增。")
    if audio_required and not observation(reply.get("audio")):
        raise ValueError("本轮需要音轨，缺少实际听到的声音和时间。")
    if not nonempty(reply.get("proposal")) or not nonempty(reply.get("playtest")):
        raise ValueError("需要独立方案和实玩验收。")


def check(args):
    if args.gemini.resolve() == args.codex.resolve():
        raise ValueError("需要两份分别保存的独立分析。")
    source = json.loads((args.packet / "source.json").read_text(encoding="utf-8"))
    if digest(Path(source["video"])) != source["sha256"]:
        raise ValueError("原视频已变化，请重新准备同一份材料。")
    if digest(args.packet / "shared-prompt.txt") != source["prompt_sha256"]:
        raise ValueError("共享简报已变化，请用同一版本重新派题。")
    for name, path, modes in (
        ("Gemini", args.gemini, {"video"}),
        ("Codex", args.codex, {"video", "local_video"}),
    ):
        try:
            check_reply(read_reply(path), modes, source["audio_required"])
        except (OSError, ValueError) as error:
            raise ValueError(f"{name}：{error}") from error
    return {
        "status": "needs_visual_verification",
        "video": source["video"],
        "message": "两份回执格式齐备。Codex 仍须逐项播放原片核对观察；涉及声音时也要听原片。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("prepare")
    start.add_argument("--video", type=Path, required=True)
    start.add_argument("--brief", type=Path, required=True)
    start.add_argument("--out", type=Path, required=True)
    start.add_argument("--audio-required", action="store_true")
    receipt = commands.add_parser("check")
    receipt.add_argument("--packet", type=Path, required=True)
    receipt.add_argument("--gemini", type=Path, required=True)
    receipt.add_argument("--codex", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = prepare(args) if args.command == "prepare" else check(args)
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=True))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
