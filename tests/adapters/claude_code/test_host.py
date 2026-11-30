import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skill_rsi.adapters.registry import get_adapter
from skill_rsi.adapters.claude_code.recovery import restore


class HostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name).resolve()
        self.state = self.project / "state"
        self.adapter = get_adapter("claude")
        self.settings = self.project / ".claude/settings.local.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"env":{"ORIGINAL":"yes"}}')
        self.mcp = self.project / ".mcp.json"
        self.mcp.write_text('{"mcpServers":{"other":{"command":"example"}}}')
        self.note = self.project / "units.txt"
        self.note.write_text("Duration is measured in milliseconds.")
        self.reg = self.adapter.attach(self.project, self.state, observe=True, command=sys.executable,
                                       checkpoint_paths=["units.txt"], mcp_paths=["units.txt"])

    def hook(self, name, **kw):
        args = json.loads(self.settings.read_text())["hooks"][name][0]["hooks"][0]["command"]
        raw = {"hook_event_name": name, "cwd": str(self.project), "session_id": "s1", **kw}
        return json.loads(subprocess.check_output(shlex.split(args), input=json.dumps(raw).encode()))

    def test_registration_callback_and_scoped_detach(self):
        self.assertFalse(self.adapter.probe(self.project, self.state)["loaded"])
        self.hook("SessionStart", source="startup")
        self.assertTrue(self.adapter.probe(self.project, self.state)["loaded"])
        self.assertEqual(self.adapter.detach(self.project,self.state)["phase"],"unregistered")
        self.assertFalse(self.adapter.probe(self.project,self.state)["loaded"])
        self.assertEqual(json.loads(self.settings.read_text()), {"env":{"ORIGINAL":"yes"}})
        self.assertEqual(set(json.loads(self.mcp.read_text())["mcpServers"]), {"other"})
        self.assertEqual(self.adapter.detach(self.project,self.state)["phase"],"absent")

    def test_restore_matches_session_owner_source_and_is_idempotent(self):
        self.hook("PreCompact", trigger="auto")
        self.hook("PreCompact", trigger="auto")
        snapshot_event = {"session_id":"s1","cwd":str(self.project),"hook_event_name":"PreCompact","trigger":"auto"}
        for _ in range(2):
            restore(self.project, self.state, self.reg["registration_id"], snapshot_event)
        def result(session="s1", owner=None):
            return restore(self.project, self.state, owner or self.reg["registration_id"],
                           {"session_id":session,"source":"compact","cwd":str(self.project),"hook_event_name":"SessionStart"})
        self.assertEqual(result("s2"), {})
        self.assertEqual(result(owner="other"), {})
        self.note.write_text("changed")
        self.assertEqual(result(), {})
        self.note.write_text("Duration is measured in milliseconds.")
        self.assertIn("milliseconds",result()["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(result(), {})
        restore(self.project, self.state, self.reg["registration_id"], snapshot_event)
        self.assertIn("milliseconds",result()["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(any(r.get("delivery_status")=="hook_response_prepared"
                            for r in self.adapter.observations(self.project,self.state)))

    def test_session_import_preserves_native_pair_and_digest(self):
        rows=[{"sessionId":"A","uuid":"a","type":"assistant","message":{"content":[
            {"type":"tool_use","id":"call","name":"Read","input":{"file_path":"units.txt"}}]}},
              {"sessionId":"A","uuid":"u","parentUuid":"a","type":"user","message":{"content":[
                  {"type":"tool_result","tool_use_id":"call","content":"ms"}]}}]
        path=self.project/"native.jsonl"
        data="".join(json.dumps(r)+"\n" for r in rows)
        path.write_text(data)
        run,=self.adapter.read(path,format="session")
        self.assertEqual(run.identity["native_session_id"],"A")
        self.assertEqual(run.events[-1]["parent_event_id"],run.events[0]["event_id"])
        self.assertEqual(path.read_text(),data)

    def test_registered_stdio_mcp(self):
        command=json.loads(self.mcp.read_text())["mcpServers"]["skill-rsi"]
        req=[{"jsonrpc":"2.0","id":1,"method":"tools/list"},
             {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"skill_rsi_read","arguments":{"path":"units.txt"}}}]
        output=subprocess.check_output([command["command"],*command["args"]],
                                       input="".join(json.dumps(r)+"\n" for r in req).encode())
        replies=[json.loads(line)["result"] for line in output.splitlines()]
        self.assertIn("skill_rsi_read",[t["name"] for t in replies[0]["tools"]])
        self.assertIn("milliseconds",replies[1]["content"][0]["text"])
