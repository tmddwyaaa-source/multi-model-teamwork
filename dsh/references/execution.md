# DSH 运行设计制作批次

适用于已确认方向、需要具体美术决策或分批交付的任务。准备已登录的 Antigravity CLI、Git 和 Python 3.11+。当前 Paean / DSH 会话读工单后执行。

## 用同一候选完成首单、执行和验收

在 PowerShell 中，`$Teamwork` 指向本 Skill 的 `scripts/teamwork.py`，`$Project` 是候选 Git 项目，`$Round` 是尚未使用的本地目录。Paean 工作区中优先使用项目内的 `.dsh-teamwork/轮次名`，脚本会在此根目录保留本地 Git 忽略规则。开轮使用干净的候选。需要代理时，在子命令前加 `--windows-proxy`。例子使用界面美术，会附带内置的 Google 前端设计指南。场景造型、材质和视觉动画使用 `--direct-art world`。非美术直接派工的已定玩法制作可以省略 `--direct-art` 和 `--gameplay-lock`。

```powershell
python $Teamwork --project $Project --round $Round plan --brief brief.txt --acceptance acceptance.json --image baseline.png --allow src/hud --direct-art interface --gameplay-lock locked.txt
python $Teamwork --project $Project --round $Round build
# 当前 DSH 会话按 build 的输出实际编辑代码并自测，然后交回。
python $Teamwork --project $Project --round $Round return-build
# 查看差异并提交候选，从正常入口取证。将证据绑定同一提交。
$Candidate = git -C $Project rev-parse HEAD
python $Teamwork --project $Project --round $Round test --item match-entry
python $Teamwork --project $Project --round $Round review --candidate $Candidate --evidence evidence.json
python $Teamwork --project $Project --round $Round check
```

`plan` 返回 `work_order_ready` 表示 本地脚本已校验并保存 Gemini 回传的制作指令。此时可立即报告已发单。`build` 返回工单的具体要求和允许范围。`return-build` 检查 Git 可见改动，记录实际改了哪些文件，再由 DSH 检查并提交。范围检查反映可被 Git 看到的改动。实际权限仍由 Paean / DSH 宿主决定。

若 `review` 返回 `design_changes` 且来源为 `gemini_reply`，返工单已落盘。对同一候选重新 `build`，执行后 `return-build`，再提交并重取证。纯工程项以实际测试为准。发布前用 `check` 验证必需项及证据版本；发布须有用户授权。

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

## 恢复与异常

- `status` 查看首单、DSH 执行登记和复审状态。`--timeout` 仅管 Gemini 的模型调用。DSH 的实际执行按当前会话运行，回复分别说明失败发生在哪一步。
- 工单已落盘，Gemini 随后断开时，照已存工单接着做。当前 DSH 会话中断时，确认原会话已停止，在同一工作区运行 `build --resume`。核对未提交差异和最后实测，再完成剩余工作。若用户撤回该工单，确认工作区没有未交回改动后运行 `cancel-build` 释放登记。
- 首单缺失时，继续可以独立做的复现、取证和测试。若用户明确批准过具体视觉方案，直接派工失败后可在基线上用 `takeover --reason "具体原因" --approved-direction approved.json`，再执行正常接单和交回。文件内容为 `{"directives":[{"location":"位置","change":"用户批准的改法","acceptance":"可见标准"}]}`。
- 候选复审失联、局部通过或素材不完整时，保留最后候选、各项证据和待验项，交付授权范围内的试玩结果。从相同候选继续补证据，有实质改动则在新候选复核。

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
