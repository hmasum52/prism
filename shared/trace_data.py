"""Common trace data for terminal and Streamlit views."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from shared.run_files import read_run, run_directories


@dataclass
class TraceRun:
    directory: Path
    model: str
    row: dict
    events: list


def children_by_parent(spans):
    children = defaultdict(list)
    for span in sorted(spans, key=lambda span: span["id"]):
        children[span["parent"]].append(span)
    return children


def subtree(children, span, depth=0):
    yield depth, span
    for child in children[span["id"]]:
        yield from subtree(children, child, depth + 1)


def load_runs(directories, *, on_read_error=None):
    seen = set()
    for directory in directories:
        for folder in run_directories(directory.resolve()):
            if folder in seen:
                continue
            seen.add(folder)
            try:
                results, spans = read_run(folder)
            except OSError as error:
                if on_read_error is None:
                    raise
                on_read_error(error)
                continue
            children = children_by_parent(spans)
            top, = children[None]
            attrs = top["attrs"]
            model = results.get("run", {}).get("model") or attrs.get("model")
            if "rows" in results:
                by_scenario = {(s["attrs"]["scenario"], s["attrs"]["baseline"]): s
                               for s in children[top["id"]] if s["type"] == "WORKFLOW"}
                for row in results["rows"]:
                    span = by_scenario[row["scenario"], row["baseline"]]
                    yield TraceRun(folder, model or "Unknown", row, list(subtree(children, span)))
            else:
                calls = sum((results.get("model_calls") or {}).values()) or sum(s["type"] == "CHAT" for s in spans)
                row = {"scenario": results["scenario"], "baseline": "prism-pi" if attrs.get("agent_runtime", "").startswith("pi ") else "prism-tinyagent",
                       "category": ["smoke"],
                       "status": results["status"], "files": results.get("files", {}), "detected": None,
                       "notified": sorted({s["attrs"]["actor"] for s in spans if s["type"] == "NOTIFY"}),
                       "llm_calls": calls, "tokens": {}, "failures": [results["error"]] if results.get("error") else []}
                yield TraceRun(folder, model or ("Scripted" if results.get("mode") == "scripted" else "Unknown"),
                               row, list(subtree(children, top)))


def event_label(span):
    attrs = span["attrs"]
    kind = span["type"]
    if span["status"] == "error":
        return span.get("error", "event failed")
    if kind == "CHAT":
        if attrs.get("input_tokens") is not None:
            mode = "cached" if attrs.get("cache_hit") else "live"
            if attrs.get("cache_hit") and attrs.get("model_latency_s") is not None:
                mode += f", original model time {attrs['model_latency_s']} s"
            return f"{attrs['input_tokens']} in, {attrs['output_tokens']} out, {mode}"
        if attrs.get("tool_calls") is not None:
            return f"{attrs['tool_calls']} tool calls"
    if kind == "TOOL":
        result = attrs.get("result") or ""
        if attrs.get("rejected") or result.startswith("WRITE REJECTED"):
            return "REJECTED"
        if result:
            return result.splitlines()[0][:80]
    if kind == "OPERATION":
        result = str(attrs.get("result") or ("dispatched" if attrs.get("dispatched") else "skipped"))
        return result.splitlines()[0][:80]
    if kind == "AGENT" and attrs.get("ended"):
        used = attrs.get("iterations_used")
        prefix = f"{used - attrs.get('iterations_before', 0)} calls, " if used is not None else ""
        return f"{prefix}ended on {attrs['ended']}"
    return attrs.get("decision") or attrs.get("outcome") or ""
