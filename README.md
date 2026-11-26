# Multi-Model Teamwork

一个用于游戏制作的 Codex Skill。Gemini 负责未定的玩法和美术设计、制作指令和复审。Codex 负责派工、实现、集成与实玩验收。适合需要多轮制作的新游戏、重大改动，以及需要两种独立判断的设计问题。

## 怎么协作

- 改法已定的小改直接做，从实际入口验证。
- 单个开放的玩法或美术问题先拿 Gemini 的制作指令，实现后对同一个候选复审。
- 核心方向未定时，双方拿同一份原材，各自先出稿。Codex 汇报实质分歧和验证办法，方向确定后由 Gemini 排制作批次，Codex 派工并实玩。高影响改动由未参与实现的 Codex 子代理查漏。

## 在 Windows 安装

准备 Codex、Python 3.11 或更新版本，以及已登录并能调用 Gemini 4 Neon High 的 Antigravity CLI（`agy`）。确保 PowerShell 能运行 `agy`。如果它没有加入 `PATH`，可在启动 Codex 的环境里把 `AGY_EXE` 指到可执行文件的绝对路径。

```powershell
git clone https://github.com/tmddwyaaa-source/multi-model-teamwork.git "$env:USERPROFILE\.codex\skills\multi-model-teamwork"
```

私有仓库需要用有访问权限的 GitHub 账号克隆。若已装有同名 Skill，可先备份原目录，再克隆到该位置。用新 Codex 会话试运行。

> 使用 `$multi-model-teamwork`。我想新增一个球场机关。让 Gemini 和 Codex 基于同一份材料独立给方案，先告诉我两边的主要分歧，等我确认玩法方向再制作。

## 当前实测范围

- 文字和 PNG/JPEG 使用仓库自带的 [Gemini 调用脚本](scripts/gemini_review.py)。制作阶段可复用同一个 Gemini 会话。可选的 `--windows-proxy` 需要运行者自行准备代理启动器，并通过 `AGY_WINDOWS_PROXY` 提供 `.ps1` 的绝对路径。启动器需能转发 `acp --sandbox`。
- 原片附件通过交互式 `agy` 验证过短片的片头、中段和片尾。完整视频目前依赖该附件入口，按实际看到的内容记录覆盖，音轨单独核对。[原片交接说明](references/video-handoff.md)
- 下一轮项目实测重点是验到受影响的交互状态、玩家最终行为，以及线上实际运行的版本和关键操作。[批次记录](references/round-record.md)

执行流程见 [SKILL.md](SKILL.md)。
