"""Private MCP tool for Gemini to dispatch a single scoped Codex order."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import teamwork

SERVER = "teamwork"
TOOL = "dispatch_codex"
ACP_TOOL = f"mcp_{SERVER}_{TOOL}"
PROPERTIES = {
    key: {"type": "string", "minLength": 1, "maxLength": 2000}
    for key in ("location", "change", "acceptance")
}
SCHEMA = {
    "type": "object",
    "properties": {
        "directives": {
            "type": "array", "minItems": 1, "maxItems": 5,
            "items": {"type": "object", "properties": PROPERTIES, "required": list(PROPERTIES),
                      "additionalProperties": False},
        },
    },
    "required": ["directives"],
    "additionalProperties": False,
}


def server_for(args, folder, plan):
    spec = folder / "job.json"
    teamwork.save(spec, {
        "project": str(args.project), "base": plan["base"], "allowed": plan["allowed"],
    })
    return {"name": SERVER, "command": sys.executable,
            "args": [str(Path(__file__).resolve()), str(spec)], "env": []}


def work_order(spec, arguments, *, source="gemini_mcp"):
    if not isinstance(arguments, dict):
        raise teamwork.WorkflowError("工单参数必须是对象。")
    rows = teamwork.validate_directives({"decision": "ready", "directives": arguments.get("directives")})
    if len(rows) > 5 or any(len(row[key]) > 2000 for row in rows for key in PROPERTIES):
        raise teamwork.WorkflowError("每张工单最多五条可执行修改。")
    directives = [{key: row[key].strip() for key in PROPERTIES} for row in rows]
    try:
        json.dumps(directives, ensure_ascii=False).encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise teamwork.WorkflowError("工单含无效 Unicode 字符，请保留文字含义并重新提交。") from exc
    config = teamwork.load(spec)
    project = Path(config["project"])
    teamwork.require_clean(project)
    if teamwork.head(project) != config["base"]:
        raise teamwork.WorkflowError("这张工单绑定的候选已变，请由主控重新取证。")

    receipt = spec.parent / "dispatch.json"
    queued = {"status": "dispatched", "next": "工单已保存。主控将单独启动 GPT；当前仅结束发单。"}
    # Claim first; publish with a rename so readers never observe a partial receipt.
    claim = spec.parent / "dispatch-claim"
    try:
        claim.mkdir()
    except FileExistsError as exc:
        if receipt.is_file() and teamwork.load(receipt)["directives"] == directives:
            return queued
        raise teamwork.WorkflowError("该回合的工单已被锁定，将继续使用第一张工单。") from exc
    pending = claim / "pending.json"
    teamwork.save(pending, {
        "source": source, "base": config["base"], "directives": directives,
        "status": "dispatched", "execution": "separate", "at": teamwork.now(),
    })
    pending.replace(receipt)
    return queued


def mcp_result(method, params, spec):
    if method == "initialize":
        return {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": "1.0"}}
    if method == "tools/list":
        return {"tools": [{"name": TOOL, "inputSchema": SCHEMA, "description":
                 "把限定范围的美术制作指令交给 GPT 工作器。每项给出位置、具体改法和通过条件。"
                 "新证据证明设计走样时可发返工单。只用于可立即执行的美术决定。"}]}
    if method == "tools/call" and params.get("name") == TOOL:
        try:
            value = work_order(spec, params.get("arguments"))
            failed = False
        except (teamwork.WorkflowError, OSError, ValueError, KeyError) as exc:
            value = {"status": "error", "message": str(exc)}
            failed = True
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=True)}],
                "isError": failed}
    if method == "ping":
        return {}
    raise KeyError(method)


def serve(spec):
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            response["result"] = mcp_result(request["method"], request.get("params") or {}, spec)
        except KeyError:
            response["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(response, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    serve(parser.parse_args().spec.resolve(strict=True))
