import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@unittest.skipUnless(os.environ.get("TEST_CLAUDE_BIN"), "set TEST_CLAUDE_BIN to exercise native Claude")
class NativeHostTest(unittest.TestCase):
    def test_collect_observes_registration_then_uninstall(self):
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                message = {"id": "msg_test", "type": "message", "role": "assistant", "model": request["model"],
                           "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                           "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
                self.send_response(200)
                if request.get("stream"):
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for kind, fields in [
                        ("message_start", {"message": {**message, "content": [], "stop_reason": None}}),
                        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
                        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
                        ("content_block_stop", {"index": 0}),
                        ("message_delta", {"delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}}),
                        ("message_stop", {}),
                    ]:
                        body = json.dumps({"type": kind, **fields})
                        self.wfile.write(f"event: {kind}\ndata: {body}\n\n".encode())
                else:
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(message).encode())

        with tempfile.TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            root = Path(temp).resolve()
            project = root / "project"
            (project / ".claude").mkdir(parents=True)
            (project / ".claude/settings.local.json").write_text('{"enabledMcpjsonServers":["skill-rsi"]}')
            (project / "units.txt").write_text("milliseconds")
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"host": "claude_code", "observe": True, "checkpoint_paths": ["units.txt"],
                                       "mcp_paths": ["units.txt"]}))
            env = {"HOME": str(root), "PATH": os.environ["PATH"], "PYTHONPATH": os.getcwd(),
                   "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}", "ANTHROPIC_API_KEY": "fixture",
                   "CLAUDE_CONFIG_DIR": str(root / "home"), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
            def cli(command, *args):
                result = subprocess.run([sys.executable, "-m", "skill_rsi", "--state-dir", str(root/"state"),
                                         command, "--host", "claude_code", "--project", str(project), *args],
                                        capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return json.loads(result.stdout)

            binary = os.environ["TEST_CLAUDE_BIN"]
            cli("setup", "--config", str(cfg), "--command", binary)
            def collect():
                return cli("collect", "--command", binary, "--prompt", "Say ok", "--model", "claude-sonnet-4-6",
                           "--timeout", "40")["native_init"]
            active = collect()
            self.assertTrue(any(s["name"] == "skill-rsi" and s["status"] == "connected" for s in active["mcp_servers"]))
            self.assertIn("skill-rsi-recovery", [p["name"] for p in active["plugins"]])
            self.assertTrue(cli("doctor", "--command", binary)["hosts"][0]["probe"]["loaded"])
            cli("uninstall")
            after = collect()
            self.assertNotIn("skill-rsi", [s["name"] for s in after["mcp_servers"]])
            self.assertNotIn("skill-rsi-recovery", [p["name"] for p in after["plugins"]])
            server.shutdown()
