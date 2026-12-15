"""Observable operations shared by the two replay engines."""
import json
import subprocess
from contextlib import contextmanager


def read_head(root):
    """Read committed bytes without stripping whitespace or inventing a newline."""
    def git_bytes(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True).stdout

    paths = git_bytes("ls-tree", "-rz", "--name-only", "HEAD").decode().split("\0")
    return {p: git_bytes("show", f"HEAD:{p}").decode() for p in paths if p}


def has_markers(content):
    return any(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in content.splitlines())


def search_files(files, query):
    return [p for p, content in files.items() if query in content]


def is_edit(step):
    return step["op"] == "write" or (step["op"] == "call" and step["tool"] == "edit")


def scheduled_steps(steps, result):
    """Choose a revised step only when its actor received the notice by the deadline."""
    if not any("on_notice" in step for step in steps):
        yield from steps
        return

    first_notice = {}
    for step in steps:
        response = step.get("on_notice")
        at = first_notice.get(step["actor"])
        if response and at is not None and at <= response["by_step"]:
            yield {**step, **response["step"], "t": step["t"], "actor": step["actor"]}
        else:
            yield step
        for actor in result["notified"]:
            first_notice.setdefault(actor, step["t"])


class Operations:
    def __init__(self, tracer):
        self.tracer = tracer
        self.events = []
        self.seen = set()
        self.duplicates = 0

    @contextmanager
    def request(self, step):
        event = {"t": step["t"], "actor": step["actor"], "path": step.get("path"),
                 "op": step["op"], "tool": step.get("tool", step["op"]),
                 "requested": True, "dispatched": False, "completed": False,
                 "suppressed": False, "based_on": step.get("based_on")}
        with self.tracer.span("OPERATION", event["tool"], **event) as attrs:
            self.events.append(event)
            try:
                yield event
            finally:
                event["suppressed"] = not event["dispatched"]
                if step["op"] == "call" and event["dispatched"]:
                    key = (step["parallel_group"], step["tool"], step.get("path"),
                           json.dumps(step["args"], sort_keys=True))
                    self.duplicates += key in self.seen
                    self.seen.add(key)
                attrs.update(event)
