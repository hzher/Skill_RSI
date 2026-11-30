"""Claude plugin entry point. Only communicates with the per-launch loopback server."""
import http.client
import json
import os
import sys

PROMPT = ("You can manage the history sent to the model using the skill-rsi-clm context tools. "
          "Call status to inspect the current revision and editable completed tool exchanges. "
          "Use show to inspect an exchange. Use edit with that revision, drop IDs, and a concise "
          "replacement note preserving decisions, constraints, and unfinished work.")

def call(name, args):
    conn = http.client.HTTPConnection("127.0.0.1", int(os.environ["SKILL_RSI_CLM_PORT"]), timeout=10)
    try:
        conn.request("POST", "/control", json.dumps({"name": name, "args": args}),
                     {"Authorization": "Bearer " + os.environ["SKILL_RSI_CLM_CONTROL"]})
        response = conn.getresponse()
        result = json.loads(response.read())
        if response.status != 200:
            raise ValueError(result.get("error", "control request failed"))
        return result
    finally:
        conn.close()

def schema(name, description, properties, required):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False}}

TOOLS = [
    schema("status", "List editable historical tool exchanges and the current revision.", {}, []),
    schema("show", "Read a visible exchange by ID.", {"id": {"type": "string"}}, ["id"]),
    schema("edit", "Remove complete exchanges from subsequent requests and optionally replace memory.",
           {"revision": {"type": "integer"}, "drop": {"type": "array", "items": {"type": "string"}},
            "note": {"type": "string"}}, ["revision", "drop"]),
]

def main():
    if sys.argv[1:] == ["--start"]:
        event = json.load(sys.stdin)
        call("loaded", {"session": event["session_id"], "cwd": event["cwd"]})
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": PROMPT}}))
        return
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        method, params = request.get("method"), request.get("params", {})
        if method == "initialize":
            reply["result"] = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                               "serverInfo": {"name": "skill-rsi-clm", "version": "1.0.0"}}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/call":
            try:
                if params.get("name") not in {"status", "show", "edit"}:
                    raise ValueError("unknown tool")
                text = json.dumps(call(params["name"], params.get("arguments", {})), ensure_ascii=False)
                reply["result"] = {"content": [{"type": "text", "text": text}]}
            except (ValueError, KeyError, OSError) as exc:
                reply["result"] = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        else:
            reply["error"] = {"code": -32601, "message": "method not found"}
        print(json.dumps(reply), flush=True)

if __name__ == "__main__":
    main()
