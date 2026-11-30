"""Opt-in real CLI with a deterministic loopback Messages endpoint."""
import json
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import sys
import tempfile
import threading
import unittest


@unittest.skipUnless(os.environ.get("TEST_CLAUDE_BIN"), "set TEST_CLAUDE_BIN to run native Claude")
class NativePluginTest(unittest.TestCase):
    def test_plugin_tools_project_next_request(self):
        seen = []
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                tools = {t["name"].split("__")[-1]: t["name"] for t in body.get("tools", [])}
                is_main = "status" in tools and "edit" in tools
                step = len(seen) if is_main else 99
                if is_main:
                    seen.append(body)
                if step < 3:
                    block = {"type": "tool_use", "id": f"tool_{step}", "name": tools["status"], "input": {}}
                elif step == 3:
                    last = body["messages"][-1]["content"][0]["content"]
                    status = json.loads(last[0]["text"] if isinstance(last, list) else last)
                    block = {"type": "tool_use", "id": "tool_edit", "name": tools["edit"],
                             "input": {"revision": status["revision"], "drop": [status["editable"][0]["id"]],
                                       "note": "Remember milliseconds."}}
                else:
                    block = {"type": "text", "text": "finished"}
                stop = "tool_use" if block["type"] == "tool_use" else "end_turn"
                message = {"id": f"msg_{step}", "type": "message", "role": "assistant", "model": body["model"],
                           "content": [block], "stop_reason": stop, "stop_sequence": None,
                           "usage": {"input_tokens": 20, "output_tokens": 8}}
                self.send_response(200)
                if body.get("stream"):
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    events = [("message_start", {"message": {**message, "content": [], "stop_reason": None}}),
                              ("content_block_start", {"index": 0, "content_block": {**block, **({"input": {}} if stop=="tool_use" else {"text": ""})}}),
                              ("content_block_delta", {"index": 0, "delta": {"type":"input_json_delta","partial_json":json.dumps(block["input"])} if stop=="tool_use" else {"type":"text_delta","text":"finished"}}),
                              ("content_block_stop", {"index": 0}),
                              ("message_delta", {"delta": {"stop_reason": stop,"stop_sequence":None}, "usage":{"output_tokens":8}}),
                              ("message_stop", {})]
                    for event, fields in events:
                        self.wfile.write(("event: "+event+"\ndata: "+json.dumps({"type":event,**fields})+"\n\n").encode())
                else:
                    self.send_header("Content-Type","application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(message).encode())

        with tempfile.TemporaryDirectory() as td, ThreadingHTTPServer(("127.0.0.1",0), Endpoint) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            root=Path(td)
            cfg=root/"clm.json"
            cfg.write_text(json.dumps({"clm":True,"clm_upstream":f"http://127.0.0.1:{server.server_port}",
                                       "args":["--allowedTools","mcp__plugin_skill-rsi-clm_context__status","mcp__plugin_skill-rsi-clm_context__edit"]}))
            env={"ENABLE_TOOL_SEARCH":"false","HOME":td,"PATH":os.environ["PATH"],"ANTHROPIC_API_KEY":"fixture",
                 "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1","CLAUDE_CONFIG_DIR":str(root/"config")}
            run=subprocess.run([sys.executable,"-m","skill_rsi","--state-dir",str(root/"state"),"collect","--host","claude_code",
                                "--command",os.environ["TEST_CLAUDE_BIN"],"--project",td,"--config",str(cfg),
                                "--output",str(root/"capture"),"--model","claude-sonnet-4-6","--timeout","45",
                                "--prompt","Test the available context tools."],env=env,capture_output=True,text=True,timeout=55)
            server.shutdown()
            out=root/"capture"
            events=(out/"clm-events.jsonl").read_text()
            self.assertEqual(run.returncode,0,run.stdout+run.stderr+(out/"stderr.log").read_text()+events)
            self.assertEqual(len(seen),5, (out/"stdout.jsonl").read_text()[:4500]+events)
            self.assertIn("Remember milliseconds.",json.dumps(seen[-1]["messages"][0]))
            self.assertNotIn('"id": "tool_0"',json.dumps(seen[-1]["messages"]))
            self.assertIn('"event":"loaded"',events)
            self.assertIn('"event":"deactivated"',events)
