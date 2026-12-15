"""Drive one pi process in RPC mode behind the same interface as the TinyAgent adapter."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from types import SimpleNamespace

from integration.pi.server import EXTENSION, Bridge, editor_args, sse


IDLE_TIMEOUT = 180
INSTALL = re.compile(r"\S*node_modules[\\/]@earendil-works[\\/]pi-coding-agent")


class AgentError(RuntimeError):
    pass


def pi_command():
    command = shutil.which("pi")
    if command is None:
        raise AgentError("pi is not installed. Run npm install -g --ignore-scripts @earendil-works/pi-coding-agent")
    return command


def runtime_version():
    done = subprocess.run([pi_command(), "--version"], capture_output=True, text=True, timeout=60)
    return f"pi {(done.stdout or done.stderr).strip()}"


def text_of(content):
    return "".join(part.get("text", "") for part in content) if isinstance(content, list) else content or ""


class PiAgent:
    def __init__(self, respond, schemas, handlers, *, max_turns, notices=None):
        self.respond = respond
        self.max_turns = max_turns
        self.notices = notices
        self.tools = SimpleNamespace(handlers=handlers)
        self.allowed = ["read", "write", "edit"]
        if any(schema["function"]["name"] == "declare_intent" for schema in schemas):
            self.allowed.append("declare_intent")
        self.root = None  # virtual workspace path that the benchmark prompt gives the model
        self.turns = self.observations = 0
        self.pending = []  # history messages that reach the model with the next prompt
        self.history = {}  # prompt text as pi stores it, to the messages it stands for
        self.process = None

    def say(self, text):
        self.pending.append({"role": "user", "content": text})

    def observe(self, args, output):
        """A view the scenario supplies must look like a read the model made, as it does under TinyAgent."""
        self.observations += 1
        call = {"id": f"fixture-{self.observations}", "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"path": args.get("path")})}}
        self.pending += [{"role": "assistant", "content": "", "tool_calls": [call]},
                         {"role": "tool", "tool_call_id": call["id"], "content": output}]

    def _drain(self):
        return self.notices() if self.notices else []

    def _path(self, path):
        """pi runs in an empty temporary directory, so map what the model names back to the workspace."""
        if not isinstance(path, str):
            return path
        path = path.removeprefix("@").replace("\\", "/")
        cwd = self.cwd.as_posix()
        if path.casefold().startswith(cwd.casefold() + "/"):
            path = path[len(cwd) + 1:]
        path = path.removeprefix("./")
        return f"{self.root}/{path}" if self.root and not path.startswith("/") else path

    def _tool(self, body):
        name, args = body["tool"], body["args"]
        try:
            if name == "declare_intent":
                text = self.tools.handlers[name](**args)
            else:
                text = self.tools.handlers["file_editor"](**editor_args(name, {**args, "path": self._path(args["path"])}))
        except Exception as error:  # raised again by run once pi has stopped
            self.error = error
            return {"text": "The tool failed.", "rejected": True}
        return {"text": "\n\n".join([text, *self._drain()]), "rejected": text.startswith("WRITE REJECTED")}

    def _stable(self, text):
        """Replace machine paths in pi's system prompt, so prompts repeat across runs and saved traces name no user folder."""
        for cwd in (str(self.cwd), self.cwd.as_posix()):
            text = text.replace(cwd, self.root or "/workspace")
        return INSTALL.sub("pi-coding-agent", text)

    def _chat(self, body):
        self.turns += 1
        self.run_turns += 1
        if self.run_turns > self.max_turns:
            return sse({"content": "Turn budget exhausted."})
        messages = []
        for message in body["messages"]:
            text = text_of(message.get("content"))
            if message["role"] == "user" and text in self.history:
                messages += self.history[text]
            else:
                messages.append({**message, "content": self._stable(text)})
        try:
            reply = self.respond(messages, body.get("tools", []))
        except Exception as error:
            self.error = error
            raise
        if not reply.get("tool_calls"):
            self.finished = True
            self.answer = reply.get("content") or ""
        return sse(reply)

    def _start(self):
        self.directory = tempfile.TemporaryDirectory(prefix="prism-pi-", ignore_cleanup_errors=True)
        directory = Path(self.directory.name).resolve()
        self.cwd, config = directory / "work", directory / "agent"
        self.cwd.mkdir()
        config.mkdir()
        self.bridge = Bridge({"/tool": self._tool, "/close": lambda body: {},
                              "/v1/chat/completions": self._chat})
        self.bridge.timeout = 0.05
        models = {"providers": {"prism": {"baseUrl": f"{self.bridge.url}/v1", "api": "openai-completions",
                                          "apiKey": self.bridge.token, "models": [{"id": "prism-model"}]}}}
        (config / "models.json").write_text(json.dumps(models), encoding="utf-8")
        settings = {"retry": {"enabled": False}, "compaction": {"enabled": False}}
        (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        env = {**os.environ, "PI_CODING_AGENT_DIR": str(config), "PI_OFFLINE": "1",
               "PRISM_URL": self.bridge.url, "PRISM_TOKEN": self.bridge.token}
        command = [pi_command(), "--mode", "rpc", "--no-session", "--no-extensions", "--no-skills",
                   "--no-prompt-templates", "--no-context-files", "--no-themes", "--no-mcp", "--offline",
                   "--no-approve", "--tools", ",".join(self.allowed), "--extension", str(EXTENSION),
                   "--provider", "prism", "--model", "prism-model"]
        self.log = directory / "stderr.log"
        with self.log.open("w") as errors:
            self.process = subprocess.Popen(command, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8")
        self.events = Queue()

        def pump():
            for line in self.process.stdout:
                self.events.put(line)
            self.events.put(None)

        Thread(target=pump, daemon=True).start()

    def run(self, task):
        if self.process is None:
            self._start()
        self.finished, self.error, self.run_turns, self.answer = False, None, 0, ""
        # pi only takes a user prompt, so the proxy puts the real message sequence back before each model call.
        sequence = [*self.pending, *({"role": "user", "content": text} for text in [*self._drain(), task])]
        prompt = "\n\n".join(message["content"] for message in sequence if message["role"] != "assistant")
        self.history[prompt] = sequence
        self.pending = []
        self.process.stdin.write(json.dumps({"type": "prompt", "message": prompt}) + "\n")
        self.process.stdin.flush()
        seen = monotonic()
        while True:
            turns = self.run_turns
            self.bridge.handle_request()
            if turns != self.run_turns:
                seen = monotonic()
            try:
                line = self.events.get_nowait()
            except Empty:
                if monotonic() - seen > IDLE_TIMEOUT:
                    raise AgentError("pi stopped responding") from None
                continue
            if line is None:
                errors = self.log.read_text(encoding="utf-8", errors="replace").strip()
                raise AgentError(f"pi exited early. {errors[-500:]}")
            seen = monotonic()
            event = json.loads(line)
            if event.get("type") == "response" and not event.get("success"):
                raise AgentError(f"pi refused the prompt. {event.get('error')}")
            if event.get("type") == "extension_error":
                raise AgentError(f"The Prism extension failed. {event.get('error')}")
            if event.get("type") == "agent_settled":
                break
        if self.error:
            raise self.error
        if not self.finished:
            raise AgentError("pi ended without a final reply or exhausted its model turn budget")
        return self.answer

    def close(self):
        if self.process is None:
            return
        try:
            self.process.stdin.close()  # RPC mode exits when its input ends
            self.process.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
        self.bridge.server_close()
        self.directory.cleanup()
        self.process = None
