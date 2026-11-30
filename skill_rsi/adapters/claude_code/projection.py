"""Per-launch, revision-checked projection of complete Claude tool exchanges."""
import hashlib
import json


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def exchanges(messages):
    """Protect mixed assistant text/thinking, errors, user text and the newest tool pair."""
    pairs = {}
    duplicates = set()
    last_result = max((i for i, m in enumerate(messages) if isinstance(m.get("content"), list)
                       and any(b.get("type") == "tool_result" for b in m["content"])), default=-1)
    for i in range(1, last_result - 1):
        a, u = messages[i:i + 2]
        calls, results = a.get("content"), u.get("content")
        if a.get("role") != "assistant" or u.get("role") != "user":
            continue
        if not isinstance(calls, list) or not calls or not isinstance(results, list):
            continue
        if any(b.get("type") != "tool_use" or not isinstance(b.get("id"), str) for b in calls):
            continue
        if any(b.get("type") != "tool_result" or b.get("is_error") for b in results):
            continue
        ids = [b["id"] for b in calls]
        returned = [b.get("tool_use_id") for b in results]
        if len(ids) != len(set(ids)) or len(results) != len(ids) or set(ids) != set(returned):
            continue
        # Cache breakpoints may move between calls without changing exchange contents.
        pair = [{**m, "content": [{k: v for k, v in b.items() if k != "cache_control"}
                                  for b in m["content"]]} for m in (a, u)]
        key = hashlib.sha256(packed(pair)).hexdigest()
        if key in pairs:
            duplicates.add(key)
        pairs[key] = i
    return {key: i for key, i in pairs.items() if key not in duplicates}


class Projection:
    def __init__(self):
        self.anchor = None
        self.revision = 0
        self.messages = []
        self.available = {}
        self.dropped = set()
        self.note = ""

    def render(self, messages, pairs, dropped, note):
        omit = {j for key in dropped.intersection(pairs) for j in (pairs[key], pairs[key] + 1)}
        out = [m for i, m in enumerate(messages) if i not in omit]
        if note:
            first = out[0]["content"]
            blocks = [{"type": "text", "text": first}] if isinstance(first, str) else list(first)
            out[0] = {**out[0], "content": [*blocks, {"type": "text", "text": "CLM memory:\n" + note}]}
        return out

    def project(self, messages, preview=False):
        if not messages or messages[0].get("role") != "user":
            return messages
        first = messages[0]["content"]
        if isinstance(first, list):
            first = [{k: v for k, v in b.items() if k != "cache_control"} for b in first]
        anchor = hashlib.sha256(packed(first)).digest()
        pairs = exchanges(messages)
        if preview:
            return self.render(messages, pairs, self.dropped, self.note) if anchor == self.anchor else messages
        if anchor != self.anchor:
            self.dropped.clear()
            self.note = ""
            self.revision += 1
        self.anchor = anchor
        self.messages, self.available = messages, pairs
        return self.render(messages, pairs, self.dropped, self.note)

    def tool(self, name, args):
        visible = self.available.keys() - self.dropped
        if name == "status":
            return {"revision": self.revision, "note": self.note, "message_bytes": len(packed(self.messages)),
                    "editable": [{"id": k, "tool": self.messages[i]["content"][0]["name"],
                                  "bytes": len(packed(self.messages[i:i + 2]))}
                                 for k, i in self.available.items() if k in visible]}
        if name == "show" and args.get("id") in visible:
            i = self.available[args["id"]]
            return self.messages[i:i + 2]
        if name != "edit":
            raise ValueError("unknown tool or exchange")
        if type(args.get("revision")) is not int or args["revision"] != self.revision:
            raise ValueError("stale revision; call status")
        ids, note = args.get("drop"), args.get("note", self.note)
        if not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k in visible for k in ids):
            raise ValueError("protected or unknown exchange")
        if not isinstance(note, str) or len(note.encode()) > 8192:
            raise ValueError("note limit: 8192 UTF-8 bytes")
        updated = self.dropped.union(ids)
        before = self.render(self.messages, self.available, self.dropped, self.note)
        after = self.render(self.messages, self.available, updated, note)
        saved = len(packed(before)) - len(packed(after))
        if saved <= 0:
            raise ValueError("edit must shrink the serialized history")
        self.dropped, self.note = updated, note
        self.revision += 1
        return {"status": "accepted", "revision": self.revision, "saved_bytes": saved}
