# Multi-Model Teamwork · 双宿主版本

一个「Gemini 出设计与复审 + 主控模型派工、实现、实玩验收」的游戏协作 Skill。仓库按宿主分成两个目录，**两份内容互相独立，按你手上的工具选一个装**。

## 我该装哪一份

| 你的环境 | 目录 | 技能名 | 调用方式 | 版本 | 装到哪 |
|---|---|---|---|---|---|
| Codex CLI | [`codex/`](codex/) | `multi-model-teamwork` | `$multi-model-teamwork` | v0.3.0 | `~/.codex/skills/` 或 `~/.agents/skills/` |
| Paean Harness / DeepSeek Harness（DSH） | [`dsh/`](dsh/) | `dsh-gemini-teamwork` | `/dsh-gemini-teamwork` | v0.1.0 | `~/.paean-harness/skills/` |

按这几个问题判断：

- **我用的是 Codex，输入框里用 `$` 调技能** → 装 `codex/`。
- **我用的是 Paean Harness，输入框里用 `/` 调技能** → 装 `dsh/`。
- **两个都用** → 两个目录各装一份，装在不同名字下，互不影响。

两个版本的脚本**不通用**：它们各自对接宿主的技能目录约定、会话记录位置和 `agy` 调用方式。不要把 `codex/` 的脚本放进 DSH 的技能目录，反过来也一样。

## 目录结构

```
multi-model-teamwork/
├── codex/          # Codex 版（v0.3.0），内容与拆分前完全一致
│   ├── SKILL.md
│   ├── references/ scripts/ rules/ templates/ tests/ agents/
│   └── README.md   # 本版的安装、更新与实测范围
├── dsh/            # Paean / DSH 版（v0.1.0）
│   ├── SKILL.md
│   ├── references/ scripts/ rules/
│   └── README.md   # 本版的安装、更新与调用方式
├── CHANGELOG.md    # 两个变体的更新记录
└── .gitignore
```

## 共同前置条件

- 本机有可用的 Antigravity CLI（`agy`），并已登录 Google 账号，能用 Gemini 4 Neon High。
- Python 3.11 或更新。`codex/` 的技能校验和回归测试用它；`dsh/` 版在 Python 3.12 下实测。
- 送审图片走 PNG/JPEG 附件；整段原片的交接见各版本的 `references/video-handoff.md`。
- Windows 需要专用代理时，两个版本都支持 `--windows-proxy`，用 `AGY_WINDOWS_PROXY` 指向本机启动器。

## 更新记录

见 [CHANGELOG.md](CHANGELOG.md)。`codex/` 的历史版本继续由各自的版本标签保存；`dsh/` 版从本仓库分目录起单独记版本。

## 许可

各版本 `references/upstream/` 目录下保留上游项目的原始许可文件，其余文档与脚本随本仓库分发。
