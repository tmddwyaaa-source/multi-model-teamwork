# 运行一个设计制作批次

这条接入适用于一个方向已确定、仍需要 Gemini 做具体制作决定的任务。重大未定方向先按主 Skill 独立出稿、对照并定方向；把已定方向和原始材料写进本轮简报。已定的小改直接走项目原有流程。

## 接入项目

从独立 Git 候选目录运行 `teamwork.py install`，它会在该项目根目录的 `AGENTS.md` 中追加一段协作规则。保留已有内容。旧项目同步 Skill 后可以重跑 install，更新已知版本的协作段。自定义协作段保留原文，按提示手动合并。重新打开 Codex 会话让它读取；主控检查并提交指令文件，再准备该批的干净基线。安装依赖是 Git、Python 3.11+、本机已登录的 `agy` 和 Codex CLI。Windows 用本机的 `python`。路径取安装后 Skill 内的实际路径。

## 一次完整运行

下面的 `TEAMWORK` 是本机的 `scripts/teamwork.py` 绝对路径，`PROJECT` 是候选 Git 项目，`ROUND` 是项目外尚不存在的本地目录。所有子命令都从同一候选目录操作。轮次目录保存截图、模型回复和会话标识。

```sh
python3 "$TEAMWORK" --project "$PROJECT" install
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" plan --brief brief.txt --acceptance acceptance.json --image baseline.png --allow src/hud
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" --timeout 240 build
# 主控检查并提交候选，记录完整 git HEAD 到 CANDIDATE，然后从正常入口取证
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" test --item match-entry
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" review --candidate "$CANDIDATE" --evidence evidence.json
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" check
```

- **设计输入**。简报写用户原话、正常入口、锁定约束、需要 Gemini 决定的问题和截图对应状态。影响整屏时用全屏基线，再附关键状态。依赖连续过程或音轨时按 [原片交接](video-handoff.md)先验证所需媒体，当前执行入口给 Gemini 发送文字和 PNG/JPEG。
- **派工**。Gemini 收到随仓库同步的 [GEMINI.md](../rules/GEMINI.md)，返回可执行指令。只有对象、改法和可观察结果齐备才生成制作单。 `build` 调用隔离候选目录里的 Codex 工作器，返回后检查 Git 可见改动是否在允许范围内。主控负责审阅、提交、高影响改动的独立查漏，以及复审后的修正。若本机默认模型对 CLI 账号不可用，用 `build --worker-model` 指定该账号可用的模型。允许范围是工作器指令和结束时的检查。工作器的实际工具权限由 Codex 沙箱负责。
- **测试和复审**。每条工程项按 ID 执行清单里固定的项目命令。用浏览器正常入口、实际输入和关键断言验证，必要时故意制造错误，确认测试会红。修改候选后重取证。同一提交的工程项与整次设计复审各采用最近一次尝试。送审失联或只返回局部结论时，其余必要项保持待验。
- **接入交付**。把 `check` 放在使用本流程的实际发布动作前。它核对同一候选的必需项、命令及证据摘要。主控仍负责核实证据确实来自所报的场景、测试能抓住实际错误。旧轮次的回执可查阅，需逐项收口时从新基线重开一轮。

### 开工清单和候选证据

`acceptance.json` 示例。短 ID 稳定对应一项用户要求。一项可组合 `test`、`design` 和 `experience`，按它实际需要的验证填写。工程命令使用项目已有的可信测试，脚本从项目根目录执行，不经过 shell。

```json
[
  {"id":"match-entry","requirement":"第一局使用开屏那块大方冰原","scenario":"点开始并进入第一波，核对实际可走场地","test":["node","tests/verify-match-entry.js"]},
  {"id":"hud","requirement":"对手反超时能读到压力，控制区不遮落点","scenario":"窄竖屏从正常对局进入，持续操作并经历对手反超","design":"frames"}
]
```

送审证据 `evidence.json` 示例。用实际候选的完整 Git 提交替换示例值。图片路径相对证据文件目录，也可用绝对路径。

```json
{
  "candidate":"候选提交的完整 Git SHA",
  "items":{
    "hud":{
      "observation":"390×844，正常开局，先按住摇杆，随后对手反超",
      "images":[{"path":"before.png","at_seconds":6.4},{"path":"after.png","at_seconds":7.2}]
    }
  }
}
```

`image` 用于静态项。`frames` 对应同段过程中的不同画面，时间递增，观察说明写清输入和事件。`video` 与 `audio` 可声明需要原片或音轨，当前图片桥接会明确挡住该项，按[原片交接说明](video-handoff.md)保留外部核验，自动收口仍显示待验。原片入口尚未接入这道自动门禁。截图和分镜的来源及实际覆盖由主控核实。

## Gemini 直接派工

用在已有具体视觉决定的任务。界面档适合 HUD、菜单、结算页和交互反馈。场景档适合造型、构图、色彩、材质及纯视觉动画。核心玩法先在项目开局确认。反馈的外形和表现可由 Gemini 决定，触发、输入判定、数值和结算沿用已确认规则。实玩证据需要推翻原玩法时，先确认取舍并更新设计记录。

从干净的隔离 Git 候选开始。把已确认玩法和本轮边界放进 `--gameplay-lock`；`--allow` 指向具体美术文件或目录。界面用 `interface`，会随本轮请求附带已固定版本的 Google 官方前端 Skill。场景造型用 `world`。默认由 Gemini 直接回复结构化工单，脚本校验并存档。需要旧工具通道时用 `plan --dispatch-via mcp`，只允许本轮的 `dispatch_codex`。复审沿用本轮通道。超时后先查回执，缺单不能擅自制作。

```sh
python3 "$TEAMWORK" --project "$PROJECT" --round "$ROUND" plan --direct-art interface \
  --gameplay-lock locked.txt --brief brief.txt --acceptance acceptance.json --image baseline.png --allow src/hud.css
```

Gemini 首单写入 `dispatch.json` 后，`plan` 返回 `work_order_ready` 和来源 `gemini_reply` 或 `gemini_mcp`。此时主控报告「Gemini 已发单」，再从同一候选目录运行 `build`。只有工作器正常交回后才写 `order.json` 并返回 `build_returned`。主控看实际差异、提交候选，再执行同版本 `test` 和 `review`。若复审返回 `design_changes` 且来源为 `gemini_reply` 或 `gemini_mcp`，工单已排队。仍从该候选运行 `build`，提交新候选后重新取证。最终 `check` 只接受同版本回执。

`--timeout` 控制 Gemini 发单和复审时限，`plan --worker-timeout` 单独固定 GPT 执行时限。可在开轮时指定 `--worker-model` 和 `--worker-effort`，执行时也可覆盖模型和推理力度。

## 派工与复审异常

交付前运行 `teamwork.py --project "$PROJECT" --round "$ROUND" status`。命令从轮次回执区分 Gemini 首单或复审异常与 GPT 工作器异常。`model_not_found` 表示工作器选用了当前 CLI 账号不可用的模型，先核对模型设置。看实际差异再决定是否接手，避免重复执行已交回的工单。

- **首单未发出**。保留现有美术，继续复现、取证、补测试等独立工程。确有用户明确批准的视觉方案时，可在基线运行 `takeover --reason "具体原因" --approved-direction approved.json`。文件用 `{"directives":[{"location":"位置","change":"用户已批准的改法","acceptance":"可见标准"}]}`。只有批准范围内的改动可以开做。
- **工单已发，调用或工作器中断**。如果仅 Gemini 会话断开，`build` 会从已保存的 `dispatch.json` 恢复，发单成功的范围不变。若工作器已经启动又失败，先确认旧进程已退出，检查日志及实际差异。获授权接手时在该工单绑定的提交上运行 `takeover --reason "具体原因"`，按原单执行，新的视觉取舍单独挂起。每张已启动的工单至多启动一次工作器。
- **候选复审未返回**。记录候选和待验项。可交付授权范围内的试玩版，仍按同版本逐项检查收口。最后回复在异常行补接手依据和待验项。主要交付被卡住时先报异常。

## 体验验收

在原有清单项里加 `"experience":"改变轴距后，玩家在同一回头弯是否改变入弯线路"`。可以与 test 或 design 并列。保持赛道与输入设备一致，从正常入口分别开两次。只测到转向参数变化时填 insufficient。记录是谁操作的，模拟输入无法证明真人偏好。

使用与本轮相同的项目和轮次参数，执行 `playtest --item turn --evidence play.json`。下例为格式示意，请替换成真实记录。

```json
{
  "item": "turn", "candidate": "替换为完整候选提交号",
  "entry": "正常开赛进入第一个回头弯", "input": "测试者用键盘操控两套轴距",
  "baseline": "长轴距提前走外线", "observed": "短轴距改走内线",
  "reason": "同一测试者的入弯选择发生变化，仅覆盖此弯",
  "trace": "runs/turn.log", "verdict": "pass"
}
```

trace 指向独立的实玩日志或录像，相对路径从 play.json 所在目录算起。脚本存档并校验证据摘要。结论为 pass、changes 或 insufficient。status 的 experience_pending 列出待验项。check 只接受同候选最新通过记录。脚本无法判断证据是否支持结论，由主控核对。
