---
name: dsh-gemini-teamwork
description: 在 Paean 的 DeepSeek Harness（DSH）中与 Gemini 协作设计、制作或接手游戏项目。适用于参考素材探索、玩法讨论、具体美术派工和按候选版本复审。当前 DSH 会话负责实现、集成与实玩验收。已定的小改通常直接做。
metadata:
  version: "0.2.0"
---

# DSH + Gemini Teamwork v0.2.0

在 Paean 新会话输入 `/dsh-gemini-teamwork`，随后像平时一样讨论或安排项目。需要的 Gemini 调用和脚本由当前 Paean 会话操作。开始时说明本轮在探索、制作或验收哪一步，以及 Gemini 是否参与。术语学习使用用户另行点名的 Skill。

## 找方向与接手

需要进一步组织开放讨论时，参考[方向探索](references/discovery.md)。

- 用户还在找感觉时，DSH 和 Gemini 可各自自由提出想法。用户要两份独立意见时，发送同一份用户原话、锁定项和原始素材，各自保存初稿再对照。传给 Gemini 的简报不带 DSH 草稿。可以只追问其中一方。把实质分歧和影响讲给用户，按用户确认或授权确定制作方向。
- 接手旧会话时，先找最近的工单、实际候选、未提交改动、已跑测试和待验项。确认原执行者停止后，沿已批准的指令接着做。检查旧项目规则里的执行者安排，发现需要用户裁决的冲突时指出；接手不要求更新项目规则文件。
- 为恢复进度，复用[现有批次记录](references/round-record.md)。同一张本 Skill 工单由脚本登记与交回。其他 Skill 留下的工单可作为已确认依据，从实际候选续做并记载来源；其历史回执保留原状。

## 制作与验收

- 已确认改法的小改直接实现，并从实际入口验证。涉及具体美术取舍时，先让 Gemini 看全屏基线和代表状态，在批准的范围内决定可见效果、给出制作指令。玩法规则、输入语义及结算沿用用户确认的设计。
- 运行[制作批次](references/execution.md)时，Gemini 发单并保存回执就结束本次调用。当前 DSH 会话运行 `build` 领取，直接编辑和自测，再运行 `return-build` 验证范围并登记交回。发现返工单时同样处理。
- DSH 从用户真实入口实玩和取证，记录版本、实际输入、设备或模拟视口和观察结果。截屏用于静态问题，有序帧用于观察指定时间点，完整时序或音轨按[原片交接](references/video-handoff.md)处理。核心改动需要独立查漏时，只在宿主确有独立执行能力且能获得所需证据时使用。
- Gemini 只签所见的设计项。DSH 签功能、集成和实玩。最终候选的必要回执缺失时保留待验。若 Gemini 未完成首单，已有明确批准方案的部分可以继续，并行做取证和独立工程，待定美术等有效指令。异常在交付末尾注明阶段、完成范围和待验项；异常阻塞主要交付时放在开头。

## 调用 Gemini

使用 Skill 目录内的 `scripts/gemini_review.py`。文字放到 UTF-8 文件，PNG/JPEG 通过 `--image` 实际附上，参数支持重复。发送后说明收到的回执、实际媒体覆盖和耗时。做文字或图片协作可续接 `--resume-session`，独立出稿开新会话。续接失败时可用现有记录新建会话，沿用已落盘的指令和证据。

调用例子。把路径换成本机 Skill 及素材的实际路径。

```powershell
python "$Skill/scripts/gemini_review.py" --role explore --prompt-file "brief.txt"
python "$Skill/scripts/gemini_review.py" --role art-review --prompt-file "candidate.txt" --image "candidate.png"
```

Windows 需要使用既有代理时加 `--windows-proxy`。本机已安装在 D 盘的 Antigravity 启动脚本可被识别，也可用 `AGY_WINDOWS_PROXY` 指定。代理只用于本次 Gemini 子进程。工程任务按 DSH 会话现有权限执行。

## 从讨论到实玩

- 只在用户手动点名时使用 `game-design-vocabulary`。可跨游戏提问、解释术语，用户明确要应用的内容才写入设计。学习进度不阻塞制作。
- 具体界面派工和复审用 `--direct-art interface` 的资料包。Google 指南提供排版与层次，[游戏控件动效](rules/game-ui-motion.md)启发形变、节奏与场景响应。让 Gemini 根据本作决定表现。若用户点名完整版动效 Skill，另读其源码示例，提炼适用部分写入简报。
- 用户目标涉及策略、手感或操作选择变化时，开工清单写 `experience`。对照基线实玩，用 [playtest](references/execution.md#体验验收) 记录证据。工程、视觉、玩家行为分开汇报。普通修复无需加这一步。
