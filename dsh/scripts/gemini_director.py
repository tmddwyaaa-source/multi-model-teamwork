"""Validate and persist Gemini's work order for the current DSH session."""
import json

import teamwork


def save_order(project, folder, plan, directives):
    rows = teamwork.validate_directives({"decision": "ready", "directives": directives})
    fields = ("location", "change", "acceptance")
    if len(rows) > 5 or any(len(row[key]) > 2000 for row in rows for key in fields):
        raise teamwork.WorkflowError("每张工单最多五条可执行修改。")
    rows = [{key: row[key].strip() for key in fields} for row in rows]
    json.dumps(rows, ensure_ascii=False).encode("utf-8", errors="strict")
    teamwork.require_clean(project)
    if teamwork.head(project) != plan["base"]:
        raise teamwork.WorkflowError("工单所用基线已经改变，请重新取证。")
    order = {"source": "gemini_reply", "base": plan["base"], "directives": rows,
             "status": "dispatched", "execution": "separate", "at": teamwork.now()}
    claim = folder / "dispatch-claim"
    try:
        claim.mkdir()
    except FileExistsError:
        receipt = teamwork.load(folder / "dispatch.json")
        if receipt["base"] == order["base"] and receipt["directives"] == rows:
            return receipt
        raise teamwork.WorkflowError("该次调用已交回一张工单。")
    pending = claim / "pending.json"
    teamwork.save(pending, order)
    pending.replace(folder / "dispatch.json")
    return order
