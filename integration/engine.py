"""Prism fixture engine for verifying the coordinator used by integrations.
Every write, whether scripted or proposed by the recovery agent, is validated against the file versions the session read and reaches main only when those versions are still current.
The affected sessions are told as soon as an overlap is visible. That can be a declared intent, a validated write or a change made outside any session.
A rejected session revises its own change with the shared recovery agent, and the revised write is validated again before it reaches main."""
import tempfile
from pathlib import Path
from shared.tools import Agent, cat_n, listing, locate
from baseline.replay import Operations, is_edit, read_head, scheduled_steps, search_files
from integration.adapter import Coordinator, files, git, put

PROMPT = """You are a software engineer working on a code repository in a group, you are responsible for the changes that are instructed by your manager.

Do not change the names of existing functions or classes, as they may be referenced from other code like unit tests, etc. Do not comment out any existing code.
When you generate code, you must maintain the original formatting of the existing code (such as whitespaces), otherwise we will not be able to search/replace blocks for code modifications.

Important rules for your private worktree.
Your workspace is {worktree_path}. It is your own git worktree and other engineers have theirs. A coordinator checks every write against the file versions you have read and copies it into the shared repository only when those versions are still current. The coordinator also tells you when another engineer changes or declares a file that you read or plan to edit. Keep the work of other engineers when you revise your own change.

Here is your task assigned by the manager.
{instruction}

When you are done, reply without calling a tool."""
FOLLOWUP = "Here is your next task from the manager.\n\n{instruction}"
REPAIR = """The coordinator did not integrate your scheduled write to {path}. It proposed this content.
{proposed}

{observation}

Your current task is the following.
{instruction}

Revise your change on top of the current file so that the other work and your own both survive, and write it again. Every write is checked again before it reaches the shared repository. When you are done, reply without calling a tool."""


def run(sc, llm):
    with tempfile.TemporaryDirectory() as tmp:
        return run_in(sc, llm, Path(tmp))


def run_in(sc, llm, tmp, *, agent_factory=None):
    steps, alias = sc["steps"], sc["alias"]
    hist, agents, current, delivered = {}, {}, {}, set()
    snaps, unfinished = {}, []
    operations = Operations(llm.tracer)
    needs_snap = any(s["op"] == "revert" for s in steps)
    tr = llm.tracer

    def notice(actor, text):
        if actor in agents:
            agents[actor].say(text)

    external = {s["actor"] for s in steps if s["op"] == "external_edit"}
    last = {s["actor"]: s["t"] for s in steps}
    initial = sc["repo"]["files"]
    coordinator = Coordinator(tmp, initial, tr, git_runner=git, on_notice=notice,
                              active=lambda actor, t: last.get(actor, 0) > t)
    main, wt, seen = coordinator.main, coordinator.worktrees, coordinator.seen
    res, st = coordinator.metrics, coordinator.state
    root = {}
    for actor in sc["actors"]:
        a = actor["id"]
        if a not in external:
            coordinator.open_session(a, initial=initial)
            root[a] = f"/workspace/{sc['id']}_worktree_{a}"

    def run_tool(a, t, name, args):
        shown, cmd = args.get("path"), args.get("command")
        if name != "file_editor":
            return f"Error, unknown tool {name}."
        if not isinstance(shown, str) or not isinstance(cmd, str):
            return "Specify a file path and an editor command."
        path, file = locate(wt[a], alias, shown, root[a])
        if path is None:
            return f"The path {shown} does not exist. Please provide a valid path."
        if file.is_dir():
            return listing(shown, file) if cmd == "view" else f"Error, {shown} is a directory."
        return coordinator.editor(a, t, {**args, "path": alias(path)}, label=shown, replay=agent_factory is None)

    def tool(a, t, name, args, *, observation=None):
        path = args.get("path")
        label = path.rsplit("/", 1)[-1] if isinstance(path, str) else path
        with tr.span("TOOL", f"{args.get('command')} {label}", actor=a, t=t, args=args) as at:
            out = run_tool(a, t, name, args) if observation is None else observation
            at.update(rejected=out.startswith("WRITE REJECTED"), result=out)
            return out

    edit_steps = {}
    for s in steps:
        if is_edit(s):
            edit_steps.setdefault(s["actor"], []).append(s)
    for a, mine in edit_steps.items():
        current[a] = sc["tasks"][mine[0]["t"]]
        agents[a] = (agent_factory or Agent)(a, PROMPT.format(worktree_path=root[a], instruction=current[a]))
        delivered.add(mine[0]["t"])
        for s in mine:  # based_on 0 means the engineer viewed the initial state before it began
            k = alias(s["path"])
            if s.get("based_on") == 0 and k in initial and k not in coordinator.reads[a]:
                args = {"command": "view", "path": f"{root[a]}/{s['path']}"}
                agents[a].observe(args, tool(a, 0, "file_editor", args))

    def recover(a, t, p, proposed, observation):
        """The coordinator asks the shared recovery agent to revise the change. Its edits are validated again by the tool."""
        agents[a].say(REPAIR.format(path=p, proposed=proposed, observation=observation, instruction=current[a]))
        agents[a].run(llm, lambda name, args: tool(a, t, name, args), why="write recovery")

    def write_snapshot(a, k, origin):
        if origin == 0:
            base = sc["repo"]["files"].get(k)
            return base, int(base is not None)
        if origin is not None:
            return hist[origin, k]
        return seen.get((a, k), (None, 0))

    def scripted_write(s, event):
        a, t, p = s["actor"], s["t"], s["path"]
        k, content = alias(p), s["content"]
        cached = write_snapshot(a, k, s.get("based_on"))
        event.update(dispatched=True, content=content)
        coordinator.reads[a].add(k)
        observation = coordinator.propose(a, t, k, content, cached, replay=True)
        event.update(completed=True, expected_version=cached[1], result="rejected" if observation else "accepted")
        if observation:
            recover(a, t, p, content, observation)
        else:
            agents[a].say(f"Your scheduled write to {p} was accepted at version {st.version[k]}.\n{content}")

    def agent_write(s, event):
        a, t, p = s["actor"], s["t"], s["path"]
        k, shown = alias(p), f"{root[a]}/{p}"
        snapshot = write_snapshot(a, k, s.get("based_on"))
        base, version = snapshot
        seen[a, k] = snapshot
        coordinator.reads[a].add(k)
        agent = agents[a]
        initial_view = (f"The path {shown} does not exist." if base is None
                        else cat_n(f"{shown} (v{version})", base))

        event["expected_version"] = version
        view = {"command": "view", "path": shown}
        agent.observe(view, tool(a, t, "file_editor", view, observation=initial_view))
        agent.say(
            f"At this step, edit only {shown}. Work from the supplied view for your first proposal. "
            "This is a small test fixture. Make the smallest change that satisfies the task and keep "
            "the existing formatting, signatures, and return types where the task allows. "
            "If the coordinator rejects it, view the current file and any stale dependencies, "
            "then retry your own change while preserving other changes. Reply after the edit is accepted."
        )
        if s.get("on_notice", {}).get("step", {}).get("path") == p:
            agent.say(f"The overlap notice narrowed your assignment to {shown}.")
        rejected = published = False

        def execute(name, args):
            nonlocal rejected, published
            path = args.get("path")
            cmd = args.get("command")
            relative, _ = locate(wt[a], alias, path, root[a]) if isinstance(path, str) else (None, None)
            target = relative is not None and alias(relative) == k
            if cmd == "view" and target and not rejected and not published:
                return tool(a, t, name, args, observation=initial_view)
            if cmd == "view":
                return tool(a, t, name, args)
            if not target or published:
                return f"Only one accepted edit to {shown} is allowed at this step."
            before = st.version.get(k, 0)
            event["dispatched"] = True
            out = tool(a, t, name, {**args, "path": shown})
            rejected |= out.startswith("WRITE REJECTED")
            published = st.version.get(k, 0) != before
            event.update(completed=True, result=out)
            return out

        agent.run(llm, execute, why="scheduled edit")
        if not published:
            unfinished.append(t)

    def step(s):
        t, a, op = s["t"], s["actor"], s["op"]
        p = s.get("path")
        if op == "read":
            if a in wt:
                args = {"command": "view", "path": f"{root[a]}/{p}"}
                out = tool(a, t, "file_editor", args)
                if a in agents:
                    agents[a].observe(args, out)
        elif is_edit(s):
            if t not in delivered:
                current[a] = sc["tasks"][t]
                agents[a].say(FOLLOWUP.format(instruction=current[a]))
                delivered.add(t)
            with operations.request(s) as event:
                if agent_factory is not None:
                    agent_write(s, event)
                elif op == "call":
                    event["dispatched"] = True
                    args = {"command": "str_replace", "path": f"{root[a]}/{p}",
                            "old_str": s["args"]["old"], "new_str": s["args"]["new"]}
                    event["result"] = tool(a, t, "file_editor", args)
                    event["completed"] = True
                    if event["result"].startswith("WRITE REJECTED"):
                        recover(a, t, p, s["args"], event["result"])
                else:
                    scripted_write(s, event)  # a shell write is validated too, since it reaches main only through the coordinator
        elif op == "call":
            with operations.request(s) as event:
                event["dispatched"] = True
                event["matches"] = search_files(files(wt[a]), s["args"]["query"])
                event["completed"] = True
        elif op == "external_edit":
            put(main, s["real"], s["content"])  # picked up by sync at the end of the step
        elif op == "declare":
            coordinator.declare(a, t, [alias(q) for q in s["paths"]])
        elif op == "checkout":
            git(wt[a], "checkout", "-f", "-B", s["ref"])  # acts on the session worktree only
        elif op == "revert":
            snap = snaps[(a, s["to_step"])]
            for q in files(wt[a]):
                if q not in snap:
                    (wt[a] / q).unlink()  # deletions stay in the worktree, no scenario needs them in main
            for q, c in snap.items():
                put(wt[a], q, c)
            for q, c in files(wt[a]).items():  # restored files that differ from what the session saw are validated like any write
                if c != (seen.get((a, q)) or (None, 0))[0]:
                    observation = coordinator.propose(a, t, q, c, seen.get((a, q), (None, 0)),
                                                      command="revert", replay=True)
                    if observation:
                        recover(a, t, q, c, observation)
        # commit and land have no counterpart, validated writes are already committed in main. wait does nothing.
        if needs_snap and a in wt:
            snaps[(a, t)] = files(wt[a])
        coordinator.sync(t)
        if p and (op == "read" or is_edit(s)):
            hist[t, alias(p)] = seen.get((a, alias(p)), (None, 0))

    for s in scheduled_steps(steps, res):
        with tr.span("TASK", f"t={s['t']} {s['actor']} {s['op']} {s.get('path', '')}".strip(), t=s["t"], actor=s["actor"], op=s["op"], path=s.get("path"), note=s.get("note")) as at:
            step(s)
            at["files"] = files(main)  # workspace after the step, for the viewer
    head = read_head(main)
    return {"files": files(main), "head": head, "detected": res["detected"], "notified": sorted(res["notified"]),
            "conflicts": res["conflicts"], "duplicates": operations.duplicates, "operations": operations.events,
            "integrations": st.log, "repairs": coordinator.repairs,
            "edits_before_detection": len(res["writes"]) if res["edits"] is None else res["edits"],
            **({"unfinished": unfinished} if agent_factory is not None else {})}
