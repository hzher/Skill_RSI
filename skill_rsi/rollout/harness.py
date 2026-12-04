"""Per-process routing for native CLIs and custom loop-owning harnesses."""

import json
import os
from pathlib import Path
import signal
import subprocess
import time


def command_argv(value, base):
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
        raise ValueError("Commands must be nonempty argv arrays")
    return [str((base / item).resolve()) if (base / item).is_file() else item for item in value]


def launch_spec(harness, config, session_id, workspace, root, prompt):
    name = harness["name"]
    proxy = config["proxy_url"].rstrip("/")
    env = dict(os.environ)
    # Only the parent verifier/proxy can use these credentials.
    for key in (config.get("api_key_env"), config.get("admin_key_env")):
        if key:
            env.pop(key, None)
    env.update(OPENAI_BASE_URL=proxy + "/v1", OPENAI_API_KEY=session_id,
               ANTHROPIC_BASE_URL=proxy, ANTHROPIC_API_KEY=session_id,
               ANTHROPIC_AUTH_TOKEN=session_id,
               SKILL_RSI_CAPTURE_URL=proxy, SKILL_RSI_CAPTURE_SESSION=session_id,
               SKILL_RSI_MODEL=config["model"], SKILL_RSI_WORKSPACE=str(workspace),
               SKILL_RSI_PROMPT_FILE=str(root / "prompt.txt"),
               SKILL_RSI_CALL_AUDIT=str(root / "call-audit.json"))
    for key in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        env.pop(key, None)
    args = harness.get("args", [])
    if name == "custom":
        argv = harness["command"] + args
    elif name == "codex":
        argv = [harness.get("command", "codex"), "exec", "--json", "--skip-git-repo-check",
                "--sandbox", "workspace-write", *args, "--model", config["model"]]
        # A custom provider avoids account routing and WebSocket fallback. These
        # invocation overrides do not modify the user's persisted CLI settings.
        options = {
            "model_provider": "skill_rsi_capture",
            "model_providers.skill_rsi_capture.name": "Skill RSI capture",
            "model_providers.skill_rsi_capture.base_url": proxy + "/v1",
            "model_providers.skill_rsi_capture.env_key": "OPENAI_API_KEY",
            "model_providers.skill_rsi_capture.wire_api": "responses",
            "model_providers.skill_rsi_capture.requires_openai_auth": False,
            "model_providers.skill_rsi_capture.supports_websockets": False,
            "approval_policy": "never",
        }
        for key, value in options.items():
            argv += ["-c", key + "=" + json.dumps(value)]
        argv += ["--", prompt]
    elif name == "claude_code":
        argv = [harness.get("command", "claude"), "--print", "--output-format", "stream-json",
                "--verbose", *args, "--model", config["model"], "--", prompt]
    else:
        raise ValueError(f"Unsupported rollout harness: {name}")
    return argv, env


def execute(argv, *, cwd, env, root, timeout, stdin=None):
    """Drain logs to files and stop the owned process group on timeout/cancellation."""
    started = time.monotonic()
    with (root / "stdout.log").open("wb") as stdout, (root / "stderr.log").open("wb") as stderr:
        with subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                              stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                              start_new_session=True) as process:
            try:
                process.communicate(input=stdin, timeout=timeout)
                status = "completed" if process.returncode == 0 else "failed"
            except subprocess.TimeoutExpired:
                status = "timeout"
            finally:
                # Descendants must not continue generating after the parent exits
                # and we take the final capture snapshot.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
    return {"status": status, "returncode": process.returncode,
            "wall_seconds": time.monotonic() - started}


def version(harness):
    if harness["name"] == "custom":
        return harness["version"]
    try:
        result = subprocess.run([harness.get("command") or
                                 ("claude" if harness["name"] == "claude_code" else "codex"), "--version"],
                                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return result.stdout.strip() if result.returncode == 0 else "unavailable"
