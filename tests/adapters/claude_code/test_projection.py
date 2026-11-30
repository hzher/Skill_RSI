import unittest
from skill_rsi.adapters.claude_code.projection import Projection


def exchange(key, text="result"):
    return [{"role": "assistant", "content": [{"type": "tool_use", "name": "Read", "id": key, "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": key, "content": text}]}]


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.state = Projection()
        self.history = [{"role":"user","content":"units?"}, *exchange("old","x"*1000), *exchange("latest")]
        self.state.project(self.history)
        self.status = self.state.tool("status", {})
        self.key = self.status["editable"][0]["id"]

    def test_edit_persists_across_requests_and_resets_at_compaction(self):
        self.assertEqual(len(self.status["editable"]),1)
        self.assertEqual(self.state.tool("show", {"id": self.key}),self.history[1:3])
        self.state.project(self.history + exchange("status"))
        self.state.tool("edit", {"revision":self.status["revision"], "drop":[self.key], "note":"ms"})
        preview = self.state.project(self.history,preview=True)
        self.assertEqual(preview[1:],self.history[3:])
        self.assertEqual(preview,self.state.project(self.history))
        self.assertEqual(self.history[0]["content"],"units?")
        reset = [{"role":"user","content":"compacted"},*self.history[3:]]
        self.assertEqual(self.state.project(reset),reset)
        self.assertEqual(self.state.tool("status", {})["note"],"")

    def test_invalid_edits_leave_state_unchanged(self):
        for changes in [{"revision":-1}, {"drop":["unknown"]}, {"note":"y"*8193}, {"note":"y"*5000}]:
            with self.assertRaises(ValueError):
                self.state.tool("edit", {"revision":self.status["revision"],"drop":[self.key],**changes})
        self.assertEqual(self.state.project(self.history),self.history)

    def test_mixed_content_failures_and_ambiguous_pairs_are_protected(self):
        for block in [{"type":"thinking","thinking":"private"}, {"type":"text","text":"decision"}]:
            history=[self.history[0],*exchange("old"),*exchange("latest")]
            history[1]["content"].append(block)
            self.state.project(history)
            self.assertEqual(self.state.tool("status",{})["editable"],[])
        for update in [{"is_error":True},{"tool_use_id":"wrong"}]:
            history=[self.history[0],*exchange("old"),*exchange("latest")]
            history[2]["content"][0].update(update)
            self.state.project(history)
            self.assertEqual(self.state.tool("status",{})["editable"],[])
        self.state.project([self.history[0],*exchange("dup"),*exchange("dup"),*exchange("latest")])
        self.assertEqual(self.state.tool("status",{})["editable"],[])
