# DSH Gemini Teamwork v0.2.0（`dsh-gemini-teamwork`）

Paean Harness / DeepSeek Harness（DSH）里的多模型协作技能：Gemini 看素材、给设计改法和美术派工，当前 DSH 会话负责实现、集成与实玩验收。

Codex 版在仓库的 [`codex/`](../codex/) 目录，两者脚本不通用。

## 装到哪

在 Paean 中优先使用下列安装位置。

| 根目录 | 用途 |
|---|---|
| `~/.paean-harness/skills/` | Paean Harness 自己的根（推荐） |
| `~/.agents/skills/` | 多个 agent 工具共用的根 |

独立 DSH 与 Paean 的技能目录可能不同。使用旧的 `~/.dsh/skills/` 前，先确认当前客户端能发现技能。

### Windows

```powershell
$src = "https://github.com/tmddwyaaa-source/multi-model-teamwork.git"
$stage = "$env:USERPROFILE\.mmt-repo"
$dst = "$env:USERPROFILE\.paean-harness\skills\dsh-gemini-teamwork"
gh repo clone tmddwyaaa-source/multi-model-teamwork $stage
robocopy "$stage\dsh" $dst /E
```

日常更新：

```powershell
git -C "$env:USERPROFILE\.mmt-repo" pull --ff-only
robocopy "$env:USERPROFILE\.mmt-repo\dsh" "$env:USERPROFILE\.paean-harness\skills\dsh-gemini-teamwork" /E
```

### macOS

```sh
mkdir -p "$HOME/.paean-harness/skills/dsh-gemini-teamwork"
gh repo clone tmddwyaaa-source/multi-model-teamwork "$HOME/.mmt-repo"
cp -R "$HOME/.mmt-repo/dsh/." "$HOME/.paean-harness/skills/dsh-gemini-teamwork/"
```

## 装完怎么用

在 Paean 新会话里输入 `/dsh-gemini-teamwork`，然后像平时一样聊项目或安排制作。开始时说明这一轮是在探索、制作还是验收，以及 Gemini 是否参与。

脚本直接调用：

```powershell
python scripts/gemini_review.py --role explore --prompt-file "brief.txt"
python scripts/gemini_review.py --role art-review --prompt-file "candidate.txt" --image "candidate.png"
```

`--image` 可以重复；送审文字写进 UTF-8 文件。续接同一轮对话用 `--resume-session`，独立出稿开新会话。Windows 需要走既有代理时加 `--windows-proxy`。

## 依赖

| 依赖 | 说明 |
|---|---|
| `agy`（Antigravity CLI） | 必须在 `PATH` 里，或用 `AGY_EXE` 指向可执行文件的绝对路径 |
| Google 账号登录 | 用 `agy` 交互式登录一次，确认能用 Gemini 4 Neon High |
| Python 3.11+ | 本版在 3.12 下实测 |
| 代理（可选） | `AGY_WINDOWS_PROXY` 指向本机 PowerShell 启动器，配合 `--windows-proxy` 使用 |

## 文件构成

```
dsh/
├── SKILL.md                  # 技能入口
├── references/
│   ├── discovery.md          # 方向探索
│   ├── execution.md          # 制作批次
│   ├── round-record.md       # 批次记录
│   ├── video-handoff.md      # 原片交接
│   └── upstream/             # 上游参考技能（保留原许可）
├── rules/GEMINI.md           # Gemini 侧的规则
└── scripts/
    ├── teamwork.py           # 工单登记与交回
    ├── gemini_review.py      # 调 Gemini 审阅
    ├── gemini_director.py    # 校验并落盘 Gemini 的工单
    └── video_handoff.py      # 原片交接
```

## 分工

- Gemini 只签它实际看到的设计项；DSH 会话签功能、集成和实玩。
- 已定的美术小改直接做，从实际入口验证。
- 核心改动需要独立查漏时，用未参与实现的子代理。
- 最终候选的必要回执缺失时保留待验，不当作已完成。
