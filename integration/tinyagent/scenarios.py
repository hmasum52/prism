"""Run TinyAgent edits on the benchmark timeline and score the outcome."""
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter
from typing import NamedTuple

import yaml

from integration.engine import run_in
from integration.tinyagent.agent import RUNTIME, PrismAgent
from shared.tools import TOOLS
from shared.tracer import Tracer, tokens


ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "baseline"
FIXTURES = ROOT / "data" / "test"
MAX_TURNS = 12


def load_scenario(path):
    # The existing benchmark CLI resolves its local modules from baseline.
    original = sys.path.copy()
    sys.path.insert(0, str(BASELINE))
    try:
        from baseline.run import load
        from baseline.scoring import score
    finally:
        sys.path[:] = original
    tasks = yaml.safe_load((BASELINE / "tasks.yaml").read_text(encoding="utf-8"))
    return load(path, tasks), score


class Host(NamedTuple):
    """The coding agent a runner puts on top of Prism."""
    agent: type
    runtime: str
    label: str
    baseline: str
    directory: Path | None  # where runs and caches go, None means beside the TinyAgent runner


TINYAGENT = Host(PrismAgent, RUNTIME, "TinyAgent", "prism-tinyagent", None)


class ScenarioModel:
    def __init__(self, generate, tracer, model):
        self.generate = generate
        self.tracer = tracer
        self.model = model
        self.calls = []

    def chat(self, actor, messages, tools):
        request = messages.copy()
        started = perf_counter()
        with self.tracer.span("CHAT", f"{actor} model call", actor=actor, model=self.model, cache_hit=False) as attrs:
            attrs.update(messages=request, prompt_hash=hashlib.sha256(json.dumps(request).encode()).hexdigest()[:12])
            usage = {"input_tokens": None, "output_tokens": None}
            self.calls.append(usage)
            try:
                reply = self.generate(request, tools)
            finally:
                attrs["model_latency_s"] = round(perf_counter() - started, 3)
            for key in usage:
                usage[key] = reply.get(key)
            attrs["cache_hit"] = reply.get("cache_hit", False)
            attrs.update(usage, response={"role": "assistant", "content": reply.get("content"),
                                         "tool_calls": reply.get("tool_calls", [])})
            return reply


class ScenarioAgent:
    def __init__(self, actor, task, agent_class=PrismAgent):
        self.actor = actor
        self.agent = agent_class(None, TOOLS, {}, max_turns=MAX_TURNS)
        self.say(task)

    def say(self, text):
        self.agent.say(text)

    def observe(self, args, output):
        self.agent.observe(args, output)

    def run(self, llm, execute, why):
        agent = self.agent
        agent.respond = lambda messages, tools: llm.chat(self.actor, messages, tools)
        agent.tools.handlers["file_editor"] = lambda **args: execute("file_editor", args)
        with llm.tracer.span("AGENT", why, actor=self.actor) as attrs:
            agent.run("Use the file editor to complete the current assignment.")
            attrs["ended"] = "text reply"


def run_scenario(path, output, generate, model, host=TINYAGENT):
    scenario, score = load_scenario(path)
    output.mkdir(parents=True, exist_ok=False)
    tracer = Tracer(output / "trace.jsonl")
    llm = ScenarioModel(generate, tracer, model)
    scenario_id = scenario["id"]
    agents = []

    def make_agent(actor, task):
        agents.append(ScenarioAgent(actor, task, host.agent))
        agents[-1].agent.root = f"/workspace/{scenario_id}_worktree_{actor}"  # the path run_in puts in the prompt
        return agents[-1]

    metadata = {"protocol": f"{host.label} on a scripted timeline", "model": model, "temperature": 0, "seed": None,
                "scenarios": [scenario_id], "agent_runtime": host.runtime}
    with tracer.span("WORKFLOW", "run", **metadata) as run:
        with tracer.span("WORKFLOW", scenario_id, scenario=scenario_id, baseline=host.baseline) as workflow:
            result, criteria = {}, {}
            try:
                with tempfile.TemporaryDirectory(prefix=f"{host.baseline}-") as directory:
                    result = run_in(scenario, llm, Path(directory), agent_factory=make_agent)
                with tracer.span("TASK", "score oracles"):
                    criteria, failures = score(scenario, result)
                    if result["unfinished"]:
                        failures.append(f"No accepted edit at steps {result['unfinished']}")
                status = "fail" if failures else "pass"
            except (OSError, RuntimeError, ValueError) as error:
                status = "error"
                failures = [str(error)]
            finally:
                for agent in agents:
                    getattr(agent.agent, "close", lambda: None)()
            count = len(llm.calls)
            row = {"scenario": scenario_id, "baseline": host.baseline, "category": scenario["category"],
                   "status": status, "pass": status == "pass", "criteria": criteria, "failures": failures,
                   "files": {}, "detected": None, "notified": [], **result, "llm_calls": count,
                   "tokens": tokens(llm.calls)}
            row["phase_tokens"] = {"scheduled edits": row["tokens"]}
            workflow.update(passed=row["pass"], outcome=status, detected=row["detected"],
                            notified=row["notified"], llm_calls=count)
        run.update(llm_calls=count, network_calls=count)
    (output / "results.json").write_text(json.dumps({"run": metadata, "rows": [row]}, indent=2) + "\n",
                                         encoding="utf-8")
    return row
