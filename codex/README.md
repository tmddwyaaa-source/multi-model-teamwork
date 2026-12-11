> **本目录是 Codex 版，内容与 v0.3.0 完全一致。** 仓库根另有 Paean / DeepSeek Harness 用的 [`dsh/`](../dsh/) 变体，两者脚本不通用，别混用。本目录的安装命令在下方，已按新的目录结构改好。

# Multi-Model Teamwork v0.3.0

一个用于探索和制作游戏的 Codex Skill。还说不清想做什么时，Gemini 先带来几个能感受到差别的片段，Codex 可用小原型帮助判断。方向明确后，Gemini 给设计和制作指令并复审，Codex 负责派工、实现与实玩验收。

[更新日志](CHANGELOG.md) · [GitHub 版本标签](https://github.com/tmddwyaaa-source/multi-model-teamwork/tags)

## 怎么协作

- 改法已定的小改直接做，从实际入口验证。
- 只有一个模糊感觉或参考时，从[方向探索](references/discovery.md)开始。先看片段、给反馈，有需要再做小原型。
- 单个开放的玩法或美术问题先拿 Gemini 的制作指令，实现后对同一个候选复审。
- 有需要独立判断的核心问题时，双方拿同一份原材，各自先出稿。Codex 汇报实质分歧和验证办法，方向确定后由 Gemini 排制作批次，Codex 派工并实玩。高影响改动由未参与实现的 Codex 子代理查漏。

## 安装与同步

两台电脑以 GitHub 的 `main` 为共同版本。每台电脑准备 Codex、Python 3.11 或更新版本，并在本机运行 Antigravity CLI（`agy`）登录 Google 账号，发一句简单问题确认能用 Gemini 4 Neon High。仓库同步 Skill 文档和脚本。Gemini 登录、会话、代理配置和项目素材按设备单独管理。[Antigravity CLI 安装](https://antigravity.google/docs/getting-started?tab=cli)

### macOS

在终端使用已安装的 [GitHub CLI](https://cli.github.com/)。第一次执行 `gh auth login`，用有权访问私有仓库的账号登录。已经登录可跳过。

仓库现在按宿主分目录，先浅克隆到工作区，再把 `codex/` 的内容装成技能目录。

```sh
mkdir -p "$HOME/.agents/skills/multi-model-teamwork"
gh repo clone tmddwyaaa-source/multi-model-teamwork "$HOME/.mmt-repo"
cp -R "$HOME/.mmt-repo/codex/." "$HOME/.agents/skills/multi-model-teamwork/"
```

日常更新用这两条命令。

```sh
git -C "$HOME/.mmt-repo" pull --ff-only
cp -R "$HOME/.mmt-repo/codex/." "$HOME/.agents/skills/multi-model-teamwork/"
```

使用 Google 的默认安装位置时，终端若找不到 `agy`，可以直接运行 `"$HOME/.local/bin/agy"` 完成登录。Skill 自带的调用脚本也会查找该位置。

### Windows

已登录 GitHub CLI 后，在 PowerShell 运行下列命令。已安装并连接到本仓库的电脑直接用下面的同步命令。

```powershell
gh repo clone tmddwyaaa-source/multi-model-teamwork "$env:USERPROFILE\.mmt-repo"
robocopy "$env:USERPROFILE\.mmt-repo\codex" "$env:USERPROFILE\.codex\skills\multi-model-teamwork" /E
```

日常更新用这两条命令。

```powershell
git -C "$env:USERPROFILE\.mmt-repo" pull --ff-only
robocopy "$env:USERPROFILE\.mmt-repo\codex" "$env:USERPROFILE\.codex\skills\multi-model-teamwork" /E
```

如果已经有同名 Skill，先备份现有文件，再接入仓库。首次安装和更新后，开一个新 Codex 会话试用。

## 在项目中执行

需要复用开工规则和实际派工时，按[可执行制作批次](references/execution.md)在候选项目运行接入命令。它把项目规则挂到 Codex 会读取的 `AGENTS.md`，随后把 Gemini 的设计指令交给 Codex 工作器，并检查最终候选的双路验收。

具体美术任务可用同一入口的「Gemini 直接派工」。Gemini 在明确的视觉范围发制作单与返工单，主控在工单保存后单独启动 Codex 工作器。两阶段各自计时，主控负责同版本实跑验收。

## 可选模板

- [3D WebGL 创作提示词](templates/3d-webgl-game-prompt.md) 用于一次生成一款原创 3D 游戏的三阶段制作指令。把文件交给策划 Agent，或者让 Codex 与 Gemini 先独立提案，方向确认后用模板出一份开发提示。仅在明确选择三阶段 WebGL 制作时启用。
- [项目 AGENTS.md 样例](templates/project-AGENTS.md.example) 用于希望每次打开某个项目时都有协作入口的情况。复制到实际项目根目录，命名为 `AGENTS.md`，填写入口、约束、记录和验收路径。Gemini 调用读取本次显式传入的简报，Codex 在送审时附上适用的项目约定。

## 试用

> 使用 `$multi-model-teamwork`。我只觉得把废弃机械接到角色身上的瞬间很有意思，暂时还没有定玩法。请 Gemini 先给我几个能感受到差别的片段，我想看完再说哪个有感觉。这轮先聊方向。

下一轮选一个片段，说哪一点有感觉或想改。让 Gemini 沿着这条反馈继续，发现需要试玩才能判断时再做小原型。

## 当前实测范围

- 文字和 PNG/JPEG 使用仓库自带的 [Gemini 调用脚本](scripts/gemini_review.py)。它优先使用 `AGY_EXE` 或 `PATH`，然后尝试官方安装位置。自定义安装可把 `AGY_EXE` 设为可执行文件的绝对路径。Windows 需要专用代理时，可指定 `AGY_WINDOWS_PROXY` 指向本机的 PowerShell 启动器，再使用 `--windows-proxy`。启动器需能转发 `acp --sandbox`。
- Windows 已用交互式 `agy` 的视频附件核对短片的片头、中段和片尾。macOS 初次用附件时同样核对实际接收和覆盖的片段。音轨单独核对。[原片交接说明](references/video-handoff.md)
- 下一轮项目实测重点是受影响的交互状态、玩家最终行为，以及线上实际运行的版本和关键操作。[批次记录](references/round-record.md)

执行流程见 [SKILL.md](SKILL.md)。
