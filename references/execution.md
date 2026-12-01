# 运行一个设计制作批次

这条接入适用于一个方向已确定、仍需要 Gemini 做具体制作决定的任务。重大未定方向先按主 Skill 独立出稿、对照并定方向；把已定方向和原始材料写进本轮简报。已定的小改直接走项目原有流程。

## 接入项目

从独立 Git 候选目录运行 `teamwork.py install`，它会在该项目根目录的 `AGENTS.md` 中追加一段协作规则。保留已有内容。旧项目同步 Skill 后可以重跑 install，更新已知版本的协作段。自定义协作段保留原文，按提示手动合并。重新打开 Codex 会话让它读取；主控检查并提交指令文件，再准备该批的干净基线。安装依赖是 Git、Python 3.11+、本机已登录的 `agy` 和 Codex CLI。Windows 用本机的 `python`。路径取安装后 Skill 内的实际路径。

## 一次完整运行

下面的 `TEAMWORK` 是本机的 `scripts/teamwork.py` 绝对路径，`PROJECT` 是候选 Git 项目，`ROUND` 是项目外尚不存在的本地目录。所有子命令都从同一候选目录操作。轮次目录保存截图、模型回复和会话标识。

```sh
python3 "$TEAMWORK" --project "$PROJECT" install
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" plan --brief brief.txt --image baseline.png --allow src/hud
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" --timeout 240 build
# 主控检查并提交候选，记录完整 git HEAD 到 CANDIDATE，然后从正常入口取证
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" test -- node verify-hud.js
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" review --candidate "$CANDIDATE" --evidence evidence.txt --image idle.png --image active.png
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" check
```

- **设计输入**。简报写用户原话、正常入口、锁定约束、需要 Gemini 决定的问题和截图对应状态。影响整屏时用全屏基线，再附关键状态。依赖连续过程或音轨时按 [原片交接](video-handoff.md)先验证所需媒体，当前执行入口给 Gemini 发送文字和 PNG/JPEG。
- **派工**。Gemini 收到随仓库同步的 [GEMINI.md](../rules/GEMINI.md)，返回可执行指令。只有对象、改法和可观察结果齐备才生成制作单。 `build` 调用隔离候选目录里的 Codex 工作器，返回后检查 Git 可见改动是否在允许范围内。主控负责审阅、提交、高影响改动的独立查漏，以及复审后的修正。若本机默认模型对 CLI 账号不可用，用 `build --worker-model` 指定该账号可用的模型。允许范围是工作器指令和结束时的检查。工作器的实际工具权限由 Codex 沙箱负责。
- **测试和复审**。将示例测试换成项目本身的可执行测试，预览检查与测试都用同一个提交。证据文件写版本、入口、设备或视口、操作和实际媒体覆盖。审美结论保留 Gemini 的原回复，工程结论记录测试退出状态。候选修订并提交后，补两路证据。对同一提交重复测试或送审时，以最近一次尝试为准。
- **接入交付**。 `check` 返回退出码 0 才代表同一候选通过两路检查。项目若已有交付脚本，把它放在真实发布动作前。这个命令能核对提交、文件摘要及回执状态；画面是否来自所报入口、测试是否覆盖完整玩法，仍由主控确认。发布按项目已有授权执行。

## Gemini 直接派工

用在已有具体视觉决定的任务。界面档适合 HUD、菜单、结算页和交互反馈。场景档适合造型、构图、色彩、材质及纯视觉动画。核心玩法先在项目开局确认。反馈的外形和表现可由 Gemini 决定，触发、输入判定、数值和结算沿用已确认规则。实玩证据需要推翻原玩法时，先确认取舍并更新设计记录。

从干净的隔离 Git 候选开始。把已确认玩法和本轮边界放进 `--gameplay-lock`；`--allow` 指向具体美术文件或目录。界面用 `interface`，会随本轮请求附带已固定版本的 Google 官方前端 Skill。场景造型用 `world`。首次授权只匹配本轮的 `dispatch_codex` 工具。

```sh
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" plan --direct-art interface \
  --gameplay-lock locked.txt --brief brief.txt --image baseline.png --allow src/hud.css
```

Gemini 在真实会话发出首单后，命令返回 `build_returned` 和来源 `gemini_mcp`。主控看实际 diff、提交候选，再执行同版本 `test` 和 `review`。复审时 Gemini 可以在原允许范围内发返工单。出现 `design_changes` 且来源为 `gemini_mcp`，工作器已经交回修改。主控核对并重新提交新候选，再从正常入口重取证，复跑两路检查。每次派工留下真实工具回执和工作器日志。最终 `check` 只接受同版本工程测试和设计复审。

`--worker-model`、`--worker-effort`、`--worker-timeout` 可给接入项目指定工作器。当前入口用文字和 PNG/JPEG 作评审。关键动画和操作用能说明过程的证据。调用中断时，先核对轮次目录的工单与工作区实际改动，再决定重试。
