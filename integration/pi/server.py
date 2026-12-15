"""The local HTTP bridge between pi processes and Prism, and the server for interactive use."""
import hmac
import json
import secrets
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count
from pathlib import Path

from integration.adapter import Coordinator, IntegrationError, git
from shared.tracer import Tracer


EXTENSION = Path(__file__).resolve().parent / "prism.ts"


def editor_args(tool, args):
    """Translate a pi tool call into a Coordinator.editor command."""
    if tool == "read":
        return {"command": "view", **{key: args[key] for key in ("path", "offset", "limit") if key in args}}
    if tool == "write":
        return {"command": "write", "path": args.get("path"), "file_text": args.get("content")}
    return {"command": "edit", "path": args.get("path"), "edits": args.get("edits")}


def sse(reply):
    """Encode one complete model reply as an OpenAI chat completion stream."""
    delta = {"role": "assistant", "content": reply.get("content") or ""}
    calls = reply.get("tool_calls") or []
    if calls:
        delta["tool_calls"] = [{"index": i, "id": c["id"], "type": "function", "function": c["function"]}
                               for i, c in enumerate(calls)]
    chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]}]
    sent, received = reply.get("input_tokens") or 0, reply.get("output_tokens") or 0
    chunks.append({"choices": [], "usage": {"prompt_tokens": sent, "completion_tokens": received,
                                            "total_tokens": sent + received}})
    head = {"id": "prism", "object": "chat.completion.chunk", "created": 0, "model": "prism-model"}
    return "".join(f"data: {json.dumps({**head, **chunk})}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        # The token keeps web pages and other local users from publishing through an open port.
        expected = f"Bearer {self.server.token}"
        if not hmac.compare_digest((self.headers.get("Authorization") or "").encode(), expected.encode()):
            return self.reply(401, "Missing or wrong Prism token")
        route = self.server.routes.get(self.path)
        if route is None:
            return self.reply(404, "Unknown route")
        try:
            result = route(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        except Exception as error:  # an unanswered request would leave pi waiting
            return self.reply(400, f"{type(error).__name__}. {error}")
        if isinstance(result, str):
            return self.reply(200, result, "text/event-stream")
        self.reply(200, json.dumps(result), "application/json")

    def reply(self, status, body, kind="text/plain"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Bridge(HTTPServer):
    """Serve one request at a time on the calling thread, so routes need no extra locking."""

    def __init__(self, routes, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.routes = routes
        self.token = secrets.token_hex(16)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"


def shared_routes(coordinator):
    """Routes for pi sessions that work directly in one existing checkout."""
    steps = count(1)

    def tool(body):
        actor, name, args = body["actor"], body["tool"], body["args"]
        t = next(steps)
        try:
            if actor not in coordinator.worktrees:
                coordinator.open_session(actor)

            def relative(path):
                return (Path(body["cwd"]) / path.removeprefix("@")).resolve().relative_to(coordinator.main).as_posix()

            with coordinator.tracer.span("TOOL", f"{name} {args.get('path', '')}".strip(), actor=actor, t=t,
                                         args=args) as span:
                if name == "declare_intent":
                    coordinator.declare(actor, t, [relative(path) for path in args["paths"]])
                    text = "Intent recorded."
                else:
                    text = coordinator.editor(actor, t, editor_args(name, {**args, "path": relative(args["path"])}))
                span["result"] = text
        except (IntegrationError, OSError, ValueError) as error:
            return {"text": f"Error. {error}", "rejected": True}
        rejected = text.startswith("WRITE REJECTED")
        return {"text": "\n\n".join([text, *coordinator.drain_notices(actor)]), "rejected": rejected}

    def close(body):
        coordinator.close_session(body["actor"])
        return {}

    return {"/tool": tool, "/close": close}


def serve(repo, port=0):
    status, top = git(repo, "rev-parse", "--show-toplevel")
    if status:
        raise IntegrationError(f"{repo} is not a Git repository")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    logs = Path(__file__).resolve().parent / "cache" / "serve" / stamp
    logs.mkdir(parents=True)
    coordinator = Coordinator(logs, {}, Tracer(logs / "trace.jsonl"), repo=Path(top))
    with Bridge(shared_routes(coordinator), port) as bridge:
        print(f"Prism is coordinating {coordinator.main}")
        print("In each terminal, set these and start pi inside the repository.\n")
        print(f'  $env:PRISM_URL="{bridge.url}"; $env:PRISM_TOKEN="{bridge.token}"   # PowerShell')
        print(f'  export PRISM_URL="{bridge.url}" PRISM_TOKEN="{bridge.token}"        # bash')
        print(f'  pi -e "{EXTENSION}"\n')
        print(f"Trace {logs / 'trace.jsonl'}", flush=True)
        try:
            bridge.serve_forever()
        except KeyboardInterrupt:
            return 0
