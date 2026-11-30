"""Loopback Messages projection for an explicitly configured Claude invocation."""
import hashlib
import hmac
import http.client
import json
import os
import secrets
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .projection import Projection, packed

PLUGIN = Path(__file__).with_name("plugin")
LIMIT = 32 * 1024 * 1024


class Gateway(ThreadingHTTPServer):
    def __init__(self, upstream, output, project, session, credential, auth_header):
        self.endpoint = urlsplit(upstream)
        ep = self.endpoint
        if not ep.hostname or ep.username or ep.password or ep.query or ep.fragment:
            raise ValueError("expected an upstream base URL")
        if ep.scheme != "https" and not (ep.scheme == "http" and ep.hostname in ("127.0.0.1", "localhost", "::1")):
            raise ValueError("HTTP requires a loopback upstream")
        self.output = output
        self.project = project
        self.session = session
        self.key = secrets.token_urlsafe(32)
        self.control = secrets.token_urlsafe(32)
        self.marker = "Skill RSI CLM main session " + session
        self.credential = credential
        self.auth_header = auth_header
        self.projection = Projection()
        self.lock = threading.RLock()
        super().__init__(("127.0.0.1", 0), Handler)

    def record(self, event, **fields):
        with self.lock, (self.output / "clm-events.jsonl").open("ab") as stream:
            stream.write(packed({"event": event, "session_id": self.session, **fields}) + b"\n")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, value, status=200):
        data = packed(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        server = self.server
        route = urlsplit(self.path)
        control = route.path == "/control"
        if not control and route.path not in {"/v1/messages", "/v1/messages/count_tokens"}:
            return self.answer({"error": "unsupported route"}, 404)
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not control and self.headers.get("x-api-key"):
            token = self.headers["x-api-key"]
        if not hmac.compare_digest(token, server.control if control else server.key):
            return self.answer({"error": "unauthorized"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (65536 if control else LIMIT):
                raise ValueError("invalid body length")
            raw = self.rfile.read(length)
            body = json.loads(raw)
            if control:
                name, args = body["name"], body["args"]
                with server.lock:
                    if name == "loaded":
                        if args["session"] != server.session or Path(args["cwd"]).resolve() != server.project:
                            raise ValueError("session or project mismatch")
                        result = {"status": "loaded"}
                    else:
                        result = server.projection.tool(name, args)
                    server.record(name, revision=server.projection.revision)
                return self.answer(result)
            system = body.get("system", [])
            blocks = [{"text": system}] if isinstance(system, str) else system
            main = any(server.marker in b.get("text", "") for b in blocks)
            # Auxiliary Claude requests without the launch marker cannot consume edits.
            with server.lock:
                revision = server.projection.revision
                outgoing = raw
                if main:
                    projected = server.projection.project(
                        body["messages"], preview=route.path.endswith("/count_tokens"))
                    revision = server.projection.revision
                    if projected != body["messages"]:
                        outgoing = packed({**body, "messages": projected})
        except (TypeError, KeyError, AttributeError, ValueError) as error:
            server.record("invalid_request", reason=type(error).__name__)
            return self.answer({"error": str(error)}, 400)
        self.forward(outgoing, raw, main, revision)

    def forward(self, outgoing, raw, main, revision):
        server = self.server
        ep = server.endpoint
        connection_type = http.client.HTTPSConnection if ep.scheme == "https" else http.client.HTTPConnection
        conn = connection_type(ep.hostname, ep.port, timeout=180)
        headers = {k: v for k, v in self.headers.items() if k.lower().startswith("anthropic-")}
        headers.update({"Content-Type": "application/json", server.auth_header: server.credential})
        started = False
        request_id = uuid4().hex
        try:
            conn.request("POST", ep.path.rstrip("/") + self.path, body=outgoing, headers=headers)
            server.record("forwarded", request=request_id, main=main, route=urlsplit(self.path).path,
                          revision=revision, before_bytes=len(raw), after_bytes=len(outgoing),
                          before_sha256=hashlib.sha256(raw).hexdigest(), after_sha256=hashlib.sha256(outgoing).hexdigest())
            response = conn.getresponse()
            self.send_response(response.status)
            for key in ("Content-Type", "Content-Encoding", "Retry-After", "request-id"):
                if value := response.getheader(key):
                    self.send_header(key, value)
            self.end_headers()
            started = True
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
            server.record("response_eof", request=request_id, status=response.status)
        except (OSError, http.client.HTTPException) as error:
            server.record("transport_error", request=request_id, reason=type(error).__name__)
            if not started:
                self.answer({"error": "configured upstream unavailable"}, 502)
        finally:
            conn.close()


@contextmanager
def launch_context(upstream, project, output, session):
    key = os.environ.get("ANTHROPIC_API_KEY")
    bearer = os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if not key and not bearer:
        raise ValueError("CLM requires an explicitly configured Anthropic API key or auth token")
    with Gateway(upstream, output, project, session, key or "Bearer " + bearer,
                 "x-api-key" if key else "Authorization") as server:
        port = str(server.server_port)
        env = os.environ.copy()
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        env.update(ANTHROPIC_BASE_URL="http://127.0.0.1:" + port, ANTHROPIC_API_KEY=server.key,
                   SKILL_RSI_CLM_PORT=port, SKILL_RSI_CLM_CONTROL=server.control,
                   SKILL_RSI_CLM_PYTHON=sys.executable)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            server.record("launch", plugin_version="1.0.0")
            yield env, ["--plugin-dir", str(PLUGIN), "--append-system-prompt", server.marker,
                        "--disallowedTools", "Agent", "Task"]
        finally:
            server.shutdown()
            thread.join()
            server.record("deactivated")
