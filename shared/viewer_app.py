"""Streamlit viewer for baseline, Prism, TinyAgent, and pi results and traces."""
import argparse
import difflib
import html
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.run_files import ARTIFACTS, RUN_ROOTS, model_folder, run_directories
from shared.trace_data import event_label, load_runs

DEMO = ROOT / "demo" / "runs"
SCENARIOS = ROOT / "data" / "test"
METHODS = {"Prism": ["prism/run.py", "--engine", "prism"], "CAID": ["baseline/run.py", "--engine", "caid"],
           "STORM": ["baseline/run.py", "--engine", "storm"], "TinyAgent": ["-m", "integration.tinyagent"],
           "pi": ["-m", "integration.pi"]}


COLORS = {"WORKFLOW": "#4f9cf9", "TASK": "#8a8fa8", "AGENT": "#f0a35e", "CHAT": "#5fc98a",
          "TOOL": "#c78bf0", "COORD": "#f06a6a", "MERGE": "#e6d05a", "OPERATION": "#479c98",
          "NOTIFY": "#e08fb8", "INTEGRATE": "#7fb069", "NOTICE_DELIVERY": "#7390a2"}


# button labels only take Streamlit's named colors, so each event type gets the closest one
NAMED = {"WORKFLOW": "blue", "TASK": "gray", "AGENT": "orange", "CHAT": "green", "TOOL": "violet", "COORD": "red",
         "MERGE": "orange", "OPERATION": "blue", "NOTIFY": "red", "INTEGRATE": "green", "NOTICE_DELIVERY": "gray"}


def extent(events):
    origin = min(span["start_s"] for _, span in events)  # spans of a live run close one by one, so use the extent seen so far
    return origin, max(span["start_s"] + span["duration_s"] for _, span in events) - origin


def bar_html(span, origin, total):
    left = max(0, min((span["start_s"] - origin) / total * 100, 99)) if total else 0
    width = max(span["duration_s"] / total * 100, 0.6) if total else 1
    return (f"<div style='margin-left:{left:.1f}%;width:{min(width, 100 - left):.1f}%;"
            f"height:10px;background:{COLORS.get(span['type'], '#999')}'></div>")


RUNNING = ("<style>@keyframes pulse{{0%{{opacity:.25}}50%{{opacity:.9}}100%{{opacity:.25}}}}</style>"
           "<div style='display:flex;align-items:center;font:12px monospace;border-bottom:1px solid #8883'>"
           "<div style='width:46%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis'>"
           "<span style='color:{color}'>TASK</span> {name} <span style='opacity:.6'>running</span></div>"
           "<div style='width:8%;text-align:right;padding-right:6px'>…</div>"
           "<div style='width:46%'><div style='height:10px;background:{color};animation:pulse 1.2s infinite'></div></div></div>")


def timeline_html(events, running=None):
    """Draw event bars relative to the start of the scenario. running is (index, step name) for the step in
    progress, its row goes before events[index] and the events after it, closed inside that step, nest under it."""
    origin, total = extent(events) if events else (0, 0)
    out = []
    for index, (depth, span) in enumerate(events):
        if running and index == running[0]:
            out.append(RUNNING.format(color=COLORS["TASK"], name=html.escape(running[1])))
        if running and index >= running[0]:
            depth += 1
        color = COLORS.get(span["type"], "#999")
        label = html.escape(event_label(span))
        name = html.escape(span["name"])
        error = " <b style='color:#e55'>ERROR</b>" if span["status"] == "error" else ""
        out.append(
            "<div style='display:flex;align-items:center;font:12px monospace;border-bottom:1px solid #8883'>"
            f"<div style='width:46%;padding-left:{depth * 14}px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis'>"
            f"<span style='color:{color}'>{span['type']}</span> {name} <span style='opacity:.6'>{label}</span>{error}</div>"
            f"<div style='width:8%;text-align:right;padding-right:6px'>{span['duration_s']:.2f}s</div>"
            f"<div style='width:46%'>{bar_html(span, origin, total)}</div></div>")
    if running and running[0] >= len(events):
        out.append(RUNNING.format(color=COLORS["TASK"], name=html.escape(running[1])))
    return "".join(out)


def markdown_text(text):
    return "".join("\\" + c if c in r"\`*_[]{}()<>#+-.!|$~:" else c for c in text)


def timeline(st, events, method, key):
    """The timeline with one clickable row per event, each opening its details in a dialog."""
    origin, total = extent(events)
    st.html("<style>.st-key-timeline [data-testid=stHorizontalBlock]{border-bottom:1px solid #8883}"
            ".st-key-timeline button{min-height:0;padding:1px 0}"
            ".st-key-timeline p{font:12px monospace;margin:0}</style>")
    rows = st.container(key="timeline", gap=None)
    for depth, span in events:
        name_col, time_col, bar_col = rows.columns([46, 8, 46], gap="small", vertical_alignment="center")
        text = f"{span['name']} {event_label(span)}"
        text = text if len(text) <= 80 else text[:79] + "…"
        error = " :red[**ERROR**]" if span["status"] == "error" else ""
        label = chr(0x2003) * depth + f":{NAMED.get(span['type'], 'gray')}[{span['type']}] {markdown_text(text)}{error}"
        if name_col.button(label, key=f"tl/{key}/{span['id']}", type="tertiary"):
            open_event(st, span, method, events)
        time_col.caption(f"{span['duration_s']:.2f}s")
        bar_col.markdown(bar_html(span, origin, total), unsafe_allow_html=True)


def open_event(st, span, method, events):
    @st.dialog(f"{span['type']} {span['name']}", width="large")
    def details():
        event_body(st, span, method, events)
    details()


def load(stamp, directories):
    """Use artifact modification times to invalidate the Streamlit cache."""
    return list(load_runs(directories))


def show_event(st, depth, span, expanded, method, events):
    label = "  ".join(filter(None, (span["type"], span["name"], f"{span['duration_s']:.2f}s", event_label(span))))
    with st.expander(chr(0x2003) * depth + label, expanded=expanded):
        event_body(st, span, method, events)


def event_body(st, span, method, events):
    attrs = span["attrs"]
    st.caption(f"Event {span['id']} at {span['start_s']} s")
    if span["status"] == "error":
        st.error(span.get("error", "Event failed"))
    if span["type"] == "CHAT" and "messages" in attrs:
        st.caption(f"Model {attrs.get('model', 'Unknown')}, latency {attrs.get('model_latency_s')} s")
        messages = attrs["messages"]
        response = attrs.get("response")
        # the first user message is the task, later ones are the method's own notices sent in the user role
        task = next((i for i, message in enumerate(messages) if message["role"] == "user"), None)
        shown = list(enumerate(messages))[-4:] + ([(len(messages), response)] if response else [])
        for index, message in shown:
            role = message["role"]
            with st.chat_message("assistant" if role == "assistant" else "user"):
                st.caption(method if role == "user" and index != task else role)
                st.text(message.get("content") or "")
                for call in message.get("tool_calls") or []:
                    st.code(json.dumps(call.get("function"), indent=2), language="json")
        with st.container():
            st.caption(f"Full conversation of {len(messages)} messages")
            st.json(messages, expanded=False)
    elif span["type"] == "TOOL":
        st.json({key: value for key, value in attrs.items() if key != "result"})
        if attrs.get("result"):
            st.code(attrs["result"])
    elif span["type"] == "OPERATION" and "content" in attrs:
        st.json({key: value for key, value in attrs.items() if key != "content"})
        st.caption(f"Proposed content, {attrs.get('result') or 'not dispatched'}")
        st.code(attrs["content"], language=None)
    elif "files" in attrs:  # a step span, its snapshot is taken after the whole step including any recovery
        st.json({key: value for key, value in attrs.items() if key != "files"})
        show_step(st, span, events)
    else:
        st.json(attrs)


def main():
    import pandas as pd
    import streamlit as st

    st.set_page_config(page_title="Run traces", layout="wide")
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, action="append",
                        help="run, model, or runner directory. Repeat to compare multiple sources")
    args = parser.parse_args()
    directories = tuple(dict.fromkeys(folder for source in args.output_dir or RUN_ROOTS
                                      for folder in run_directories(source.resolve())))
    st.title("Run traces")
    if not directories:
        st.info("No saved runs were found. Pass a run directory with --output-dir.")
        return
    stamp = tuple((directory / artifact).stat().st_mtime_ns for directory in directories for artifact in ARTIFACTS)
    runs = st.cache_data(load)(stamp, directories)
    if not runs:
        st.info("The selected directories contain no scenario results.")
        return

    table = pd.DataFrame([
        {"scenario": row["scenario"], "approach": row["baseline"], "model": run.model,
         "result": row["status"].upper(), "category": ", ".join(row["category"]), "detect step": row["detected"],
         "notified": ", ".join(row["notified"]), "llm calls": row["llm_calls"],
         "input tokens": row["tokens"].get("input"), "output tokens": row["tokens"].get("output"),
         "seconds": run.events[0][1]["duration_s"]}
        for run in runs for row in [run.row]
    ])

    def open_test():
        selection = st.session_state["runs_table"]["selection"]["rows"]
        if selection:
            st.session_state.update(page="One test", selected_run=st.session_state["shown"][selection[0]])

    page = st.sidebar.radio("View", ["Overview", "One test", "Live demo"], key="page")
    if page == "Live demo":
        demo_page(st)
        return
    if page == "Overview":
        models = sorted(table["model"].unique())
        approaches = sorted(table["approach"].unique())
        selected_models = st.multiselect("Model", models, models) if len(models) > 1 else models
        selected_approaches = st.multiselect("Approach", approaches, approaches)
        visible = table[table["model"].isin(selected_models) & table["approach"].isin(selected_approaches)]
        st.session_state["shown"] = visible.index.tolist()
        st.caption("Select a row to open its trace.")
        st.dataframe(visible, width="stretch", hide_index=True, key="runs_table",
                     on_select=open_test, selection_mode="single-row")
        if not visible.empty:
            st.subheader("Passes per approach")
            st.bar_chart(visible.assign(passed=visible["result"] == "PASS").groupby("approach")["passed"].sum())
            tokens = visible.groupby("approach")[["input tokens", "output tokens"]].sum(min_count=1)
            if not tokens.isna().all().all():
                st.subheader("Tokens per approach")
                st.bar_chart(tokens)
        return

    def run_label(index):
        run = runs[index]
        return f"{run.row['scenario']} / {run.row['baseline']} / {run.model}"

    show_run(st, runs[st.sidebar.selectbox("Run", range(len(runs)), format_func=run_label, key="selected_run")])


def show_run(st, run, summary_after_timeline=False):
    row = run.row
    if not summary_after_timeline:
        show_summary(st, run)
    show_workspace(st, row["scenario"], run.events, row, key=f"{run.directory}/{row['baseline']}")
    st.subheader("Timeline")
    st.caption("Click a row to see its details.")
    timeline(st, run.events, row["baseline"], key=f"{run.directory}/{row['baseline']}")
    if summary_after_timeline:
        show_summary(st, run)
    st.subheader("Events")
    types = sorted({span["type"] for _, span in run.events})
    left, right = st.columns([3, 1])
    selected_types = left.multiselect("Event types", types, types, key=f"types/{run.directory}/{row['baseline']}")
    expanded = right.toggle("Expand all", False, key=f"expand/{run.directory}/{row['baseline']}")
    for depth, span in run.events:
        if span["type"] in selected_types:
            show_event(st, depth, span, expanded, row["baseline"], run.events)


def show_summary(st, run):
    row = run.row
    st.subheader(row["scenario"])
    st.caption(f"{row['baseline']} · {run.model} · {run.directory}")
    columns = st.columns(5)
    columns[0].metric("Result", row["status"].upper())
    columns[1].metric("Detected at step", str(row["detected"]) if row["detected"] is not None else "—")
    columns[2].metric("Notified", ", ".join(row["notified"]) or "None")
    columns[3].metric("LLM calls", row["llm_calls"])
    shown_tokens = [str(row["tokens"].get(kind, "—")) for kind in ("input", "output")]
    columns[4].metric("Tokens in / out", " / ".join(shown_tokens))
    for failure in row["failures"]:
        st.error(failure)
    if row.get("criteria"):
        with st.expander("Scoring criteria"):
            st.json({"criteria": row["criteria"], "tokens by phase": row.get("phase_tokens", {})})


def load_scenario(scenario_id):
    path = SCENARIOS / f"{scenario_id}.yaml"  # the TinyAgent smoke demo has no scenario file
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {"repo": {}}


def files_diff(old, new):
    diff = "".join(line for path in sorted(set(old) | set(new))
                   for line in difflib.unified_diff(old.get(path, "").splitlines(True),
                                                    new.get(path, "").splitlines(True), path, path))
    return diff or "No change"


def show_step(st, span, events):
    """A step as before, each write proposed during it, and after. A step's snapshot is taken once the whole step,
    recovery included, has finished, so the before and proposed views are what explain a conflict."""
    by_id = {event["id"]: event for _, event in events}

    def inside(event):
        while event is not None and event["id"] != span["id"]:
            event = by_id.get(event["parent"])
        return event is not None

    earlier = [event for _, event in events
               if event["type"] == "TASK" and "files" in event["attrs"] and event["id"] < span["id"]]
    scenario = events[0][1]["attrs"].get("scenario", "")
    before = earlier[-1]["attrs"]["files"] if earlier else load_scenario(scenario)["repo"].get("files") or {}
    stages = [("Before this step", before)]
    for _, event in events:
        attrs = event["attrs"]
        if event["type"] == "OPERATION" and "content" in attrs and attrs.get("path") and inside(event):
            title = (f"Write proposed by {attrs.get('actor')} from its read at step {attrs.get('based_on')}, "
                     f"{attrs.get('result') or 'not dispatched'}")
            stages.append((title, {attrs["path"]: attrs["content"]}))
    stages.append(("After this step", span["attrs"]["files"]))
    for index, (title, files) in enumerate(stages):
        st.markdown(f"**{title}**")
        left, right = st.columns(2)
        for path in sorted(files):
            left.code(files[path], language=None)
            left.caption(path)
        if index:  # every stage is compared with the workspace the step started from
            right.code(files_diff({path: before.get(path, "") for path in files} if index < len(stages) - 1
                                  else before, files), language="diff")
            right.caption("Change from before this step")


def show_workspace(st, scenario_id, events, row=None, key=""):
    """Step through the workspace from the scenario's initial files, through each step snapshot, to the final files."""
    sc = load_scenario(scenario_id)
    points = [("Initial", sc["repo"].get("files") or {})]
    points += [(span["name"], span["attrs"]["files"]) for _, span in events
               if span["type"] == "TASK" and "files" in span["attrs"]]
    if row is not None:
        points.append(("Final", row["files"]))
    st.subheader("Workspace")
    def version(i):
        return points[i][0] if points[i][0] in ("Initial", "Final") else f"v{i}"
    # the key carries the point count, so a live run jumps to each new step as it lands
    index = st.segmented_control("Version", range(len(points)), default=len(points) - 1,
                                 format_func=version, key=f"ws/{key}/{len(points)}")
    if index is None:  # clicking the selected version clears it, show the latest instead
        index = len(points) - 1
    name, files = points[index]
    previous = points[index - 1][1] if index else {}
    left, right = st.columns(2)
    left.caption(f"Files at {version(index)}" + ("" if name in ("Initial", "Final") else f", after step {name}"))
    for path in sorted(files):
        left.code(files[path], language=None)
        left.caption(path)
    right.caption("Change from the previous version")
    right.code(files_diff(previous, files), language="diff")
    if name == "Final":
        (st.success if row["status"] == "pass" else st.error)(f"Verdict {row['status'].upper()}")
        expected = sc.get("expected", {}).get("final_files")
        if expected:
            with st.expander("Expected final files", expanded=row["status"] != "pass"):
                for path in sorted(expected):
                    st.caption(path)
                    st.code(expected[path], language=None)


def read_spans(trace):
    spans = []
    for line in trace.read_text(encoding="utf-8").splitlines():
        try:
            spans.append(json.loads(line))
        except ValueError:  # the line being written right now
            pass
    return spans


def partial_events(spans):
    """Order the spans closed so far and indent each under the ancestors that have closed too."""
    by_id = {span["id"]: span for span in spans}
    def depth(span):
        level = 0
        while span["parent"] in by_id:
            span, level = by_id[span["parent"]], level + 1
        return level
    return [(depth(span), span) for span in sorted(spans, key=lambda span: span["id"])]


def live_trace(out):
    # the integrations stage their run beside the output folder and copies it in at the end
    for trace in [out / "trace.jsonl", *out.parent.glob(".run-stage-*/run/trace.jsonl")]:
        if trace.exists():
            return trace
    return None


def demo_page(st):
    from integration.tinyagent.model_env import load_env

    model = load_env()["MODEL"]
    job = st.session_state.get("demo")
    running = job is not None and job["proc"].poll() is None
    scenarios = sorted(path.stem for path in SCENARIOS.glob("*.yaml"))
    left, middle, right = st.columns([2, 1, 2])
    scenario = left.selectbox("Scenario", scenarios, disabled=running, key="demo_scenario",
                              index=scenarios.index("opencode-30765") if "opencode-30765" in scenarios else 0)
    mode = middle.radio("Mode", ["Cache only", "Live"], disabled=running, key="demo_mode")
    method = right.radio("Method", list(METHODS), horizontal=True, disabled=running, key="demo_method")
    if mode == "Live":
        st.warning(f"Live mode calls {model} for every reply.")
    else:
        st.caption("Cached model replies only. A missing reply fails the run instead of calling the model. "
                   "TinyAgent and pi replay the replies saved by their last live run.")
    out = DEMO / model_folder(model) / scenario / method.lower()
    marker = out.parent / f"{method.lower()}.mode"  # both modes share the run folder, so record which one made it
    if st.button("Run", type="primary", disabled=running):
        shutil.rmtree(out, ignore_errors=True)  # each run replaces the previous one
        for stage in out.parent.glob(".run-stage-*"):
            shutil.rmtree(stage, ignore_errors=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, *METHODS[method], scenario, "--output-dir", str(out)]
        live = "--live" if method in ("TinyAgent", "pi") else "--no-cache"
        command.append(live if mode == "Live" else "--cache-only")
        marker.write_text(mode, encoding="utf-8")
        log = out.parent / f"{method.lower()}.log"
        with log.open("w", encoding="utf-8") as handle:
            proc = subprocess.Popen(command, cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT)
        job = st.session_state["demo"] = {"proc": proc, "out": out, "log": log, "scenario": scenario, "method": method,
                                          "mode": mode}
        running = True
    if job is None or (job["scenario"], job["method"], job["mode"]) != (scenario, method, mode):
        # Live mode shows only a run started from this page, a saved run is offered in Cache only mode
        saved = mode != "Live" and marker.is_file() and marker.read_text(encoding="utf-8") == mode
        if saved and all((out / name).is_file() for name in ARTIFACTS):
            st.caption(f"Previous {mode.lower()} demo run of this scenario and method.")
            show_run(st, next(load_runs([out])), summary_after_timeline=True)
        else:
            st.info(f"Press Run to see the {mode.lower()} results.")
        return
    if running:
        live_view(st, job)
        return
    code = job["proc"].returncode
    if code:
        st.warning(f"The runner exited with code {code}.")
        st.code("".join(job["log"].read_text(encoding="utf-8", errors="replace").splitlines(True)[-30:]))
    if all((job["out"] / name).is_file() for name in ARTIFACTS):
        show_run(st, next(load_runs([job["out"]])), summary_after_timeline=True)


def running_step(scenario_id, events):
    """The step in progress of a live run, as (index in events where its row goes, step name), with the number of
    closed steps and of all steps. A span is written when it closes, so the step in progress is the first scenario
    step without a closed span, and its own closed events come after everything inside the closed steps."""
    steps = load_scenario(scenario_id).get("steps", [])  # ponytail: assumes steps run in file order, a retried step shifts the name
    closed = [span for _, span in events if span["type"] == "TASK" and "files" in span["attrs"]]
    if len(closed) >= len(steps):
        return None, len(closed), len(steps)
    step = steps[len(closed)]
    name = f"t={step['t']} {step['actor']} {step['op']} {step.get('path', '')}".strip()
    done = {span["id"] for span in closed}
    by_id = {span["id"]: span for _, span in events}

    def in_closed(span):
        while span is not None and span["id"] not in done:
            span = by_id.get(span["parent"])
        return span is not None

    last = max((span["id"] for _, span in events if in_closed(span)), default=-1)
    return (sum(span["id"] <= last for _, span in events), name), len(closed), len(steps)


def live_view(st, job):
    @st.fragment(run_every=1)
    def refresh():
        if job["proc"].poll() is not None:
            st.rerun()  # the run ended, redraw the page with the final view
        trace = live_trace(job["out"])
        events = partial_events(read_spans(trace)) if trace else []
        running, done, total = running_step(job["scenario"], events)
        where = f"step {done + 1} of {total}, {running[1]}" if running else "scoring"
        st.progress(done / total if total else 1.0, text=f"Running {job['method']} on {job['scenario']}, {where}")
        show_workspace(st, job["scenario"], events, key="live")
        st.subheader("Timeline so far")
        st.markdown(timeline_html(events, running), unsafe_allow_html=True)
    refresh()

if __name__ == "__main__":
    main()
