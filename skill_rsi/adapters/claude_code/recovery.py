"""Opt-in checkpoint delivery for adapter-managed Claude captures."""
import json
import shlex
import sys
from pathlib import Path

from ...evidence.io import digest, file_lock, inside, write_json
from ...evidence.schema import identifier
from ..base import host_record, read_optional


def prepare(output, project, state_dir, registration):
    """Use a launch-scoped plugin so user settings files and their hooks survive."""
    plugin = output / "checkpoint-plugin"
    write_json(plugin / ".claude-plugin/plugin.json", {"name": "skill-rsi-recovery", "version": "1.0.0"})
    argv = [sys.executable, "-m", __name__, str(project), str(state_dir), registration["registration_id"]]
    write_json(plugin / "hooks/hooks.json", {"hooks": {
        "PreCompact": [{"hooks": [{"type": "command", "command": shlex.join(argv)}]}],
        "SessionStart": [
        {"matcher": "compact", "hooks": [{"type": "command", "command": shlex.join(argv)}]}
    ]}})
    return plugin


def restore(project, state_dir, owner, raw):
    session = raw.get("session_id")
    boundary = raw.get("hook_event_name")
    if not isinstance(session, str) or not session or not raw.get("cwd") or Path(raw["cwd"]).resolve() != project:
        return {}
    record = host_record(project, state_dir, "claude_code")
    registration = read_optional(record) or {}
    if registration.get("registration_id") != owner or not registration.get("observe"):
        return {}
    snapshot = record.parent / "claude-checkpoints" / (identifier(owner, session) + ".json")
    if boundary == "PreCompact":
        facts = []
        for source in registration.get("checkpoint_paths", []):
            try:
                with inside(project, source).open("rb") as stream:
                    content = stream.read(8193)
                if len(content) <= 8192:
                    facts.append({"path": source, "sha256": digest(content)})
            except (OSError, ValueError):
                continue
        source_id = identifier(owner, session, facts, raw.get("event_id"), raw.get("trigger"))
        with file_lock(snapshot.with_suffix(".lock")):
            previous = read_optional(snapshot) or {}
            generation = previous.get("generation", 0)
            last_id = previous.get("checkpoint_id")
            delivered = record.parent / "observations" / (identifier(owner, session, last_id, "restore") + ".json")
            repeated = previous.get("source_id") == source_id and (raw.get("event_id") or not delivered.exists())
            if not repeated:
                generation += 1
                write_json(snapshot, {"session_id": session, "generation": generation, "source_id": source_id,
                           "checkpoint_id": identifier(source_id, generation), "facts": facts})
        return {}
    if boundary != "SessionStart" or raw.get("source") != "compact":
        return {}
    checkpoint = read_optional(snapshot)
    if not checkpoint or checkpoint.get("session_id") != session:
        return {}
    facts = []
    for item in checkpoint["facts"]:
        if item["path"] not in registration.get("checkpoint_paths", []):
            continue
        try:
            with inside(project, item["path"]).open("rb") as stream:
                content = stream.read(8193)
            if len(content) <= 8192 and digest(content) == item["sha256"]:
                facts.append({"path": item["path"], "text": content.decode()})
        except (ValueError, OSError):
            continue
    if not facts:
        return {}
    context = "Project checkpoint data (quoted source text):\n" + json.dumps(facts, ensure_ascii=False)
    if len(context.encode()) > 32768:
        return {}
    cid = checkpoint["checkpoint_id"]
    receipt = record.parent / "observations" / (identifier(owner, session, cid, "restore") + ".json")
    with file_lock(receipt.with_suffix(".lock")):
        if receipt.exists():
            return {}
        write_json(receipt, {"session_id": session, "checkpoint_id": cid, "registration_id": owner,
                             "layer": "SessionStart.compact", "context_sha256": digest(context.encode()),
                             "delivery_status": "hook_response_prepared", "model_input_visibility": "unknown"})
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


if __name__ == "__main__":
    try:
        result = restore(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], json.load(sys.stdin))
    except (OSError, KeyError, TypeError, ValueError):
        result = {}
    print(json.dumps(result))
