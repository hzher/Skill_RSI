"""OpenEnv capture and token-faithful data production commands."""

from pathlib import Path

from . import command


def _collect(args):
    from ..rollout.collect import collect
    return collect(args.config)


def _export(args):
    from ..rollout.export import export_batch
    return export_batch(args.batch, args.output)


def _serve(args):
    from ..rollout.proxy import serve
    return serve(args)


def register(routes):
    parser = command(routes, "rollout", "Capture and export exact-token training rollouts")
    commands = parser.add_subparsers(dest="rollout_command", required=True)
    server = command(commands, "serve", "Start the pinned OpenEnv capture proxy", _serve)
    server.add_argument("--llm-url", required=True)
    server.add_argument("--model", required=True)
    server.add_argument("--provider", choices=("openai", "anthropic", "hf", "vllm"), default="openai")
    server.add_argument("--auth-header")
    server.add_argument("--bind", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8100)
    server.add_argument("--max-output-tokens", type=int, default=8192)
    server.add_argument("--api-key-env")
    server.add_argument("--admin-key-env")
    sampling = command(commands, "collect", "Run grouped harness attempts and private verifiers", _collect)
    sampling.add_argument("--config", type=Path, required=True)
    sampling.set_defaults(exit_status=lambda result: 0 if result[
        "trainable_rollouts" if result["purpose"] == "train" else "completed_rollouts"] else 1)
    export = command(commands, "export", "Validate and export complete training groups", _export)
    export.add_argument("--batch", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)
    export.set_defaults(exit_status=lambda result: 0 if result["rollouts"] else 1)
