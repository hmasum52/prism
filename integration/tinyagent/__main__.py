"""Run the TinyAgent demo or a selected benchmark scenario through Prism."""
import argparse
import copy
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from threading import Barrier, BrokenBarrierError, Event
from time import perf_counter

from integration.adapter import Coordinator, git
from integration.tinyagent.model_env import cached_response, live_response, load_env
from integration.tinyagent.output import latest_demo
from integration.tinyagent.scenarios import FIXTURES, TINYAGENT, run_scenario
from shared.run_files import check_model_folder, model_folder, run_destination
from shared.tools import TOOLS
from shared.tracer import Tracer


FILE = "config.py"
INITIAL = "DEBUG=0\nPORT=80\n"
AFTER_A = "DEBUG=1\nPORT=80\n"
EXPECTED = "DEBUG=1\nPORT=8080\n"
EDITS = {"A": ("DEBUG=0", "DEBUG=1"), "B": ("PORT=80", "PORT=8080")}
MAX_CALLS = 12
GATE_TIMEOUT = 120


class DemoError(RuntimeError):
    pass


def managed_schemas():
    editor = copy.deepcopy(TOOLS[0])
    editor["function"]["description"] = editor["function"]["description"].replace(
        "Always use absolute file paths (starting with /)", "Use a path relative to the assigned worktree")
    editor["function"]["parameters"]["properties"]["path"]["description"] = "Workspace-relative file path."
    return [editor, {"type": "function", "function": {
        "name": "declare_intent",
        "description": "Declare the files you plan to edit. This replaces your previous declaration.",
        "parameters": {"type": "object", "properties": {
            "paths": {"type": "array", "items": {"type": "string"}}}, "required": ["paths"]},
    }}]


class FirstWriteOrder:
    def __init__(self):
        self.ready = Barrier(2, timeout=GATE_TIMEOUT)
        self.a_done = Event()
        self.a_published = False
        self.entered = set()

    def wait(self, actor):
        self.entered.add(actor)
        try:
            self.ready.wait()
        except BrokenBarrierError:
            raise DemoError("Both agents must attempt a first write after viewing version 1") from None
        if actor == "B" and (not self.a_done.wait(GATE_TIMEOUT) or not self.a_published):
            raise DemoError("Agent A must publish before agent B submits its first proposal")

    def finish(self, actor):
        if actor not in self.entered:
            self.ready.abort()
        if actor == "A":
            self.a_done.set()


def scripted_response(actor):
    old, new = EDITS[actor]
    view = ("file_editor", {"command": "view", "path": FILE})
    edit = ("file_editor", {"command": "str_replace", "path": FILE, "old_str": old, "new_str": new})
    actions = [("declare_intent", {"paths": [FILE]}), view, edit]
    if actor == "B":
        actions.extend((view, edit))
    replies = iter(enumerate(actions, 1))

    def generate(messages, tools):
        action = next(replies, None)
        if action is None:
            return {"content": "Finished."}
        index, (name, args) = action
        return {"tool_calls": [{"id": f"{actor}-{index}", "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)}}]}

    return generate


def worker(coordinator, actor, order, sequence, generate, host=TINYAGENT):
    def notices():
        with coordinator.lock:
            pending = coordinator.drain_notices(actor)
            for _ in pending:
                with coordinator.tracer.span("NOTICE_DELIVERY", f"deliver notice to {actor}", actor=actor):
                    pass
            return pending

    def respond(messages, tools):
        started = perf_counter()
        outcome = "error"
        tool_calls = None
        try:
            reply = generate(messages, tools)
            tool_calls = len(reply.get("tool_calls") or [])
            outcome = "ok"
            return reply
        finally:
            with coordinator.lock, coordinator.tracer.span(
                "CHAT", f"{actor} model call", actor=actor, call=agent.turns, outcome=outcome,
                model_latency_s=round(perf_counter() - started, 3), tool_calls=tool_calls,
            ):
                pass

    def declare_intent(paths):
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            return "Supply a list of workspace-relative paths."
        with coordinator.lock:
            t = next(sequence)
            with coordinator.tracer.span("TOOL", "declare intent", actor=actor, t=t, paths=paths):
                try:
                    coordinator.declare(actor, t, paths)
                except ValueError as error:
                    return str(error)
                return "Intent recorded."

    def file_editor(command, path, **fields):
        first = path == FILE and command not in ("view", None) and actor not in order.entered
        if first:
            with coordinator.lock:
                snapshot = coordinator.seen.get((actor, path))
                if snapshot is None or snapshot[1] != 1:
                    return "View config.py at version 1 before submitting the first edit."
            order.wait(actor)
        with coordinator.lock:
            t = next(sequence)
            with coordinator.tracer.span("TOOL", f"{command} {path}", actor=actor, t=t,
                                         command=command, path=path) as span:
                result = coordinator.editor(actor, t, {"path": path, "command": command, **fields})
                span["result"] = result
                if first and actor == "A":
                    order.a_published = coordinator.state.version[FILE] == 2
                    order.a_done.set()
                return result

    agent = host.agent(respond, managed_schemas(), {"file_editor": file_editor, "declare_intent": declare_intent},
                       max_turns=MAX_CALLS, notices=notices)
    old, new = EDITS[actor]
    task = (
        f"Change only {old} to {new} in {FILE}. Use one native tool call per turn. "
        f"First declare intent on {FILE}, then view it, then submit a str_replace for your assignment. "
        "An overlap notice is advisory in this demo. Keep your assigned edit and submit it. "
        "If Prism rejects an edit, view the file again and retry your assigned edit on the current version. "
        "Preserve the other agent's change. Reply in plain text once your own change has published."
    )
    try:
        agent.run(task)
        return agent.turns
    finally:
        order.finish(actor)
        getattr(agent, "close", lambda: None)()


def verify_demo(coordinator, trace):
    published = [(e["actor"], e["path"], e["version"]) for e in coordinator.state.log]
    if published != [("A", FILE, 2), ("B", FILE, 3)]:
        raise DemoError("Expected one publication from each agent in A then B order")
    if (coordinator.main / FILE).read_bytes() != EXPECTED.encode():
        raise DemoError("The final file must contain both assigned changes")
    for ref, content in (("HEAD~1", AFTER_A), ("HEAD", EXPECTED)):
        status, actual = git(coordinator.main, "show", f"{ref}:{FILE}")
        if status or actual != content.rstrip("\n"):
            raise DemoError(f"Commit {ref} does not preserve the expected changes")
    spans = sorted((json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()),
                   key=lambda span: span["id"])
    signals = [(s["type"], s["attrs"]) for s in spans]
    first_publish = next(i for i, (kind, _) in enumerate(signals) if kind == "INTEGRATE")
    warned = {a["actor"] for kind, a in signals[:first_publish]
              if kind == "NOTIFY" and a["reason"] == "declared intent"}
    decisions = [(i, a["actor"], a["decision"]) for i, (kind, a) in enumerate(signals)
                 if kind == "COORD" and "decision" in a]
    if warned != {"A", "B"} or [(a, d) for _, a, d in decisions] != [
        ("A", "accept"), ("B", "reject"), ("B", "accept"),
    ]:
        raise DemoError("Expected both overlap notices and an accepted, rejected, accepted write sequence")
    if not any(kind == "TOOL" and a["actor"] == "B" and a.get("command") == "view"
               for kind, a in signals[decisions[1][0] + 1:decisions[2][0]]):
        raise DemoError("Expected agent B to view the current file after the rejection")


def write_results(output):
    trace = output / "trace.jsonl"
    workflow = json.loads(trace.read_text(encoding="utf-8").splitlines()[-1])
    attrs = workflow["attrs"]
    result = {
        "scenario": "config.py concurrent edits",
        "mode": "live" if attrs["live"] else "scripted",
        "agent_runtime": attrs["agent_runtime"],
        "status": attrs.get("outcome", "fail"),
        "duration_s": workflow["duration_s"],
        "model_calls": attrs.get("model_calls"),
        "files": {FILE: attrs["final_content"]} if "final_content" in attrs else {},
        "trace": trace.name,
    }
    if "error" in workflow:
        result["error"] = workflow["error"]
    if "model" in attrs:
        result["model"] = attrs["model"]
    (output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def run_demo(output, *, live=False, host=TINYAGENT, script=scripted_response):
    output.mkdir(parents=True, exist_ok=False)
    trace = output / "trace.jsonl"
    tracer = Tracer(trace)
    try:
        with tracer.span("WORKFLOW", f"Prism {host.label} demo", live=live, agent_runtime=host.runtime) as workflow:
            env = load_env() if live else None
            if env is not None:
                workflow["model"] = env["MODEL"]
            with tempfile.TemporaryDirectory(prefix=f"{host.baseline}-") as directory:
                coordinator = Coordinator(Path(directory), {FILE: INITIAL}, tracer)
                order, sequence = FirstWriteOrder(), count(1)
                for actor in EDITS:
                    coordinator.open_session(actor)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = {a: pool.submit(worker, coordinator, a, order, sequence,
                                              live_response(env) if live else script(a), host) for a in EDITS}
                    calls = {a: future.result() for a, future in futures.items()}
                verify_demo(coordinator, trace)
            workflow.update(outcome="pass", model_calls=calls, final_content=EXPECTED)
    finally:
        write_results(output)
    return calls


def run_benchmarks(selected, runs, output_dir, *, full, cache, cache_mode, host=TINYAGENT):
    env = load_env()
    model = env["MODEL"]
    model_dir = runs / model_folder(model)
    default_model = model if output_dir is None else None
    if default_model is not None:
        check_model_folder(model_dir, model)
    generate = cached_response(live_response(env), cache, cache_mode, model)
    passed = True
    for path in selected:
        if output_dir is None:
            output = model_dir / path.stem
        else:
            output = output_dir / path.stem if full else output_dir
        with run_destination(output, force=True, model=default_model) as destination:
            extra = {} if host is TINYAGENT else {"host": host}
            result = run_scenario(path, destination, generate, model, **extra)
        print(f"{path.stem} {result['status'].upper()} with {result['llm_calls']} model calls.")
        for failure in result["failures"]:
            print(failure)
        print(f"Results {output / 'results.json'}")
        print(f"Trace {output / 'trace.jsonl'}")
        passed &= result["pass"]
    return int(not passed)


def main(host=TINYAGENT, script=scripted_response, parser=None):
    parser = parser or argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", help="benchmark scenario ID from data/test")
    parser.add_argument("--list-scenarios", action="store_true", help="list available benchmark scenario IDs")
    parser.add_argument("--all", action="store_true", help="rerun every benchmark scenario for the configured model")
    parser.add_argument("--live", action="store_true", help="use the configured model")
    parser.add_argument("--force", action="store_true", help="run live and replace the saved result")
    parser.add_argument("--cache-only", action="store_true", help="replay the model replies saved by the last live run")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    scenarios = {path.stem: path for path in sorted(FIXTURES.glob("*.yaml"))}
    if args.list_scenarios:
        print("\n".join(scenarios))
        return 0
    if args.scenario and args.all:
        parser.error("choose one scenario ID or --all")
    if args.scenario and args.scenario not in scenarios:
        parser.error(f"unknown scenario {args.scenario}. Use --list-scenarios to see available IDs")
    if args.all and not scenarios:
        parser.error("no benchmark scenarios found")
    live = args.live or args.force or args.all
    if args.cache_only and (live or not args.scenario):
        parser.error("--cache-only replays one benchmark scenario and cannot be combined with a live run")
    if args.scenario and not (live or args.cache_only):
        parser.error("a benchmark scenario requires --live, --force or --cache-only. Omit the ID for the offline smoke test")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = host.directory or Path(__file__).resolve().parent
    runs = root / "runs"
    try:
        if args.scenario or args.all:
            selected = scenarios.values() if args.all else [scenarios[args.scenario]]
            return run_benchmarks(selected, runs, args.output_dir, full=args.all, cache=root / "cache" / "replies",
                                  cache_mode="only" if args.cache_only else "force", host=host)

        default = runs / f"live-{stamp}" if live else root / "cache" / "runs" / stamp
        output = args.output_dir
        if output is None and args.force:
            output = latest_demo(runs)
        output = output or default
        with run_destination(output, force=args.force) as destination:
            calls = run_demo(destination, live=live, host=host, script=script)
    except (DemoError, OSError, RuntimeError) as error:
        print(f"Run failed. {error}", file=sys.stderr)
        return 1
    print(f"Demo passed with both edits in Git. Agent A took {calls['A']} turns and B took {calls['B']}.")
    print(f"Results {output / 'results.json'}")
    print(f"Trace {output / 'trace.jsonl'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
