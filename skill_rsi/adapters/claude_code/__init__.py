"""Claude Code CLI, native transcript, hook and Messages adapters."""

from pathlib import Path
from tempfile import TemporaryDirectory

from ..base import HostAdapter, evidence_input, host_record, read_optional
from ..session import decode_native, jsonl_sources, read_session


class Adapter(HostAdapter):
    version = "2"
    name = "claude_code"
    command = "claude"
    offline_formats = ("cli", "session", "messages")
    nodes = {
        "session_start": ("append_context", "suggest"),
        "compaction": (),
        "before_action": ("read_origin", "append_context", "suggest"),
        "tool_result": ("read_origin", "replace_tool_result", "retrieve_original", "suggest"),
        "mcp": ("retrieve_original",),
        "mcp_tool_result": ("read_origin", "replace_tool_result", "retrieve_original"),
        "mcp_before_action": ("read_origin", "append_context"),
    }
    hook_boundary = "any_event"

    def command_line(self, prompt, resume, options):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Claude Code CLI capture requires a nonempty prompt")
        command = [options.get("command") or self.command, "--print", "--output-format", "stream-json", "--verbose"]
        if options.get("model"):
            command += ["--model", options["model"]]
        if resume:
            command += ["--resume", resume]
        return [*command, *options.get("args", ()), "--", prompt]

    def decode(self, row, origin):
        return decode_native(row, origin, self.name)

    def read(self, path, *, format=None, options=None):
        archive, source = evidence_input(path, options)
        if format not in {None, *self.offline_formats}:
            raise ValueError(f"Unsupported Claude Code format {format!r}")
        if format == "messages":
            from ..gateway import read_wire
            yield from read_wire(archive, source, self.name)
            return
        patterns = ("stdout.jsonl",) if format == "cli" else ("*.jsonl",)
        for records in jsonl_sources(archive, source, options, patterns):
            yield from read_session(archive, records, self.name)

    def summarize_cli(self, stdout):
        report = {}
        for row in self.cli_rows(stdout):
            if isinstance(row.get("session_id"), str):
                report["session_id"] = row["session_id"]
            if row.get("type") == "system" and row.get("subtype") == "init":
                report["native_init"] = {k: row[k] for k in ("model", "plugins", "mcp_servers", "claude_code_version")
                                         if k in row}
            if row.get("type") == "result":
                report.update(last_turn_status=("failed" if row.get("is_error") else
                                                "completed" if row.get("subtype") == "success" else "unknown"),
                              usage=row.get("usage"), final_response=row.get("result"))
        return report

    def launch(self, command=None, *, project, state_dir, prompt=None, resume=None, options=None):
        from .recovery import prepare

        project = Path(project).resolve(strict=True)
        arguments = dict(project=project, state_dir=state_dir, prompt=prompt, resume=resume)
        registration = read_optional(host_record(project, state_dir, self.name)) or {}
        if (command is not None or registration.get("adapter_version") != self.version
                or not registration.get("observe") or not registration.get("checkpoint_paths")):
            return super().launch(command, options=options, **arguments)
        with TemporaryDirectory(prefix="skill-rsi-checkpoint-") as directory:
            plugin = prepare(Path(directory), project, state_dir, registration)
            options = dict(options or {})
            options["args"] = [*options.get("args", ()), "--plugin-dir", str(plugin)]
            return super().launch(options=options, **arguments)
