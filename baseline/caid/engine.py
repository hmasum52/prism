"""CAID baseline. Every engineer is a tool using agent that edits its own git worktree. The manager merges the engineer branch into main as the engineer finishes.
On a merge conflict the manager aborts the merge and re-runs the same engineer, who merges main into its branch, resolves and commits, then the manager merges again.
Source mechanism, JiayiGeng/CAID core/manager.py (merge, abort, stash) and core/subagent.py (conflict resolution round). Prompt text follows prompts/commit0.yaml."""
import os, subprocess, tempfile
from pathlib import Path
from shared.tools import Agent, cat_n, edit_content, listing, locate
from replay import Operations, has_markers, is_edit, read_head, scheduled_steps, search_files

ENV = {**os.environ, "GIT_AUTHOR_NAME": "caid", "GIT_AUTHOR_EMAIL": "caid@x", "GIT_COMMITTER_NAME": "caid", "GIT_COMMITTER_EMAIL": "caid@x"}
MAX_ROUNDS = 2  # max_rounds_chat in config.py, the first task is round one so one round is left for conflict resolution

# Adapted from the CAID subagent_prompt. The commit0 specific parts (stubs, test command, function list) are dropped because scenarios have no tests.
# The original tells the engineer to submit a git commit, here there is no terminal so the replay commits for it.
PROMPT = """You are a software engineer working on a code repository in a group, you are responsible for the changes that are instructed by your manager.

Do not change the names of existing functions or classes, as they may be referenced from other code like unit tests, etc. Do not comment out any existing code.
When you generate code, you must maintain the original formatting of the existing code (such as whitespaces), otherwise we will not be able to search/replace blocks for code modifications.

Important rules --- Shared Workspace:
Your workspace is {worktree_path}. ALL engineers on your team share this SAME directory. DO NOT modify files that belong to other engineers. Only edit the specific files assigned to you below. Check before modifying any file to make sure another engineer hasn't already changed it.

Here is your task assigned by the manager:
{instruction}

When you are done, reply without calling a tool. A local git commit of your work is made for you and handed to the manager for review."""
FOLLOWUP = "Here is your next task from the manager:\n\n{instruction}"
# Adapted from the CAID conflict_resolution prompt. The original asks the engineer to run git merge and git commit, here there is no terminal so the replay
# runs them. The branch is called main in the scenarios, the original says master.
CONFLICT = """Your branch has merge conflicts with main. Please resolve them:

1. `git merge main` has been run for you
2. The following files have conflicts:
{conflict_file_list}
3. Open each conflicted file, find the conflict markers (<<<<<<< HEAD, =======, >>>>>>> main), and resolve them by keeping the correct code from both sides
4. After resolving all conflicts, reply without calling a tool. `git add . && git commit -m "Resolve merge conflicts with main"` is run for you

IMPORTANT: Do NOT delete code from main that other engineers wrote. Integrate both your changes and theirs."""


def git(cwd, *a):
    r = subprocess.run(["git", *a], cwd=cwd, env=ENV, capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout.strip()


def files(d):
    d = Path(d)
    return {p.relative_to(d).as_posix(): p.read_bytes().decode() for p in d.rglob("*") if p.is_file() and ".git" not in p.relative_to(d).parts[:1]}


def put(d, path, content):
    p = Path(d) / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode())


def run(sc, llm):
    with tempfile.TemporaryDirectory() as tmp:
        return run_in(sc, llm, Path(tmp))


def run_in(sc, llm, tmp):
    steps, alias = sc["steps"], sc["alias"]
    main = Path(tmp) / "main"
    main.mkdir()
    git(main, "init", "-b", "main")
    git(main, "config", "core.autocrlf", "false")
    for p, c in sc["repo"]["files"].items():
        put(main, p, c)
    git(main, "add", "-A")
    git(main, "commit", "-m", "init")
    # Outside editors (user, editor, other) have no worktree. They edit the main checkout, as a human would.
    ext = {s["actor"] for s in steps if s["op"] == "external_edit"}
    eng = [a["id"] for a in sc["actors"] if a["id"] not in ext]
    wt, root = {}, {}
    for a in eng:  # round 1, all worktrees branch from the same base commit
        wt[a] = Path(tmp) / f"wt_{a}"
        root[a] = f"/workspace/{sc['id']}_worktree_{a}"  # fixed text so prompts and cache keys do not depend on the temp folder
        git(main, "worktree", "add", "-b", f"agent_{a}", wt[a])
    last = {a: max(s["t"] for s in steps if s["actor"] == a) for a in eng if any(s["actor"] == a for s in steps)}
    lands = {s["actor"] for s in steps if s["op"] == "land"}
    snaps, agents, delivered = {}, {}, set()
    operations = Operations(llm.tracer)
    integrations, repairs = [], []
    res = {"detected": None, "notified": set(), "conflicts": 0, "writes": []}
    edits_at_detection = None
    needs_snap = any(s["op"] == "revert" for s in steps)
    tr = llm.tracer

    def run_tool(a, t, name, args):
        """The file editor of one engineer, acting on its own worktree where nothing can be rejected."""
        shown, cmd = args["path"], args["command"]
        p, f = locate(wt[a], alias, shown, root[a])
        if name != "file_editor":
            return f"Error, unknown tool {name}."
        if p is None:
            return f"The path {shown} does not exist. Please provide a valid path."
        if f.is_dir():
            return listing(shown, f) if cmd == "view" else f"Error, {shown} is a directory."
        if cmd == "view":
            return cat_n(shown, f.read_bytes().decode()) if f.exists() else f"The path {shown} does not exist. Please provide a valid path."
        if cmd == "create":
            if f.exists():
                return f"File already exists at: {shown}. Cannot overwrite files using command `create`."
            if args.get("file_text") is None:
                return "Parameter `file_text` is required for command create."
            put(wt[a], alias(p), args["file_text"])
            res["writes"].append(t)
            return f"File created successfully at: {shown}"
        if cmd in ("str_replace", "insert"):
            if not f.exists():
                return f"The path {shown} does not exist. Please provide a valid path."
            new, err = edit_content(args, f.read_bytes().decode())
            if err:
                return err
            put(wt[a], alias(p), new)
            res["writes"].append(t)
            return f"The file {shown} has been edited. " + cat_n(shown, new)
        return f"Error, unknown command {cmd}."

    def commit(a, msg):
        git(wt[a], "add", "-A")
        return git(wt[a], "commit", "-m", msg)[0] == 0

    def merge(a, t):
        with tr.span("MERGE", f"merge {a}", actor=a, t=t) as m:
            m["attempts"] = []
            do_merge(a, t, m)
            integrations.append({"actor": a, "t": t, **m})

    def do_merge(a, t, m):
        nonlocal edits_at_detection
        if git(main, "diff", "--name-only", "--diff-filter=U")[1]:
            m["outcome"] = "main has unresolved conflicts"
            return
        # CAID states a test gate before merging, its code has none and scenarios carry no tests, so the gate is only that a commit exists
        commit(a, f"work of {a}")
        if git(main, "merge-base", "--is-ancestor", f"agent_{a}", "main")[0] == 0:
            m["outcome"] = "nothing to merge"  # no new commit
            return
        for rnd in range(MAX_ROUNDS):
            dirty = git(main, "status", "--porcelain", "-uno")[1] != ""
            if dirty:
                git(main, "stash")  # CAID stashes a dirty main before merging
            rc, _ = git(main, "merge", f"agent_{a}", "--no-edit")
            bad = git(main, "diff", "--name-only", "--diff-filter=U")[1].splitlines()
            if rc != 0:
                if not bad:
                    raise RuntimeError("merge failed without a conflict")
                git(main, "merge", "--abort")
            pop = git(main, "stash", "pop")[0] if dirty else None  # CAID ignores the result, a conflicting pop leaves markers in main unnoticed
            stash_conflicts = git(main, "diff", "--name-only", "--diff-filter=U")[1].splitlines() if pop else []
            m["attempts"].append({"main_dirty": dirty, "merge_exit": rc, "conflict_files": bad, "stash_pop_exit": pop,
                                  "stash_conflict_files": stash_conflicts, "actor_notified": bool(bad)})
            if rc == 0:
                m["outcome"] = "clean merge" if rnd == 0 else "clean merge after the conflict round"
                if pop:
                    m["outcome"] = "stash restoration conflict" if stash_conflicts else "stash restoration failed"
                return
            res["conflicts"] += 1
            res["notified"].add(a)
            if res["detected"] is None:
                res["detected"] = t
                edits_at_detection = len(res["writes"])
            if rnd == MAX_ROUNDS - 1:
                m["outcome"] = "conflict left unresolved"  # CAID defers the rest to the manager final review, not modeled
                return
            git(wt[a], "merge", "main", "--no-edit")  # conflict markers land in the engineer worktree
            agents[a].say(CONFLICT.format(conflict_file_list="\n".join(bad)))
            agents[a].run(llm, lambda name, args: tool(a, t, name, args), why="conflict round")
            if any(not (wt[a] / q).is_file() or has_markers((wt[a] / q).read_bytes().decode()) for q in bad):
                repairs.append({"t": t, "actor": a, "resolved": False})
                m["outcome"] = "unresolved conflict after repair"
                git(wt[a], "merge", "--abort")
                return
            if not commit(a, "Resolve merge conflicts with main"):
                raise RuntimeError("could not commit repaired worktree")
            repairs.append({"t": t, "actor": a, "resolved": True})

    def tool(a, t, name, args):
        with tr.span("TOOL", f"{args['command']} {args['path'].rsplit('/', 1)[-1]}", actor=a, t=t, args=args) as at:
            out = run_tool(a, t, name, args)
            at["result"] = out
            return out

    edit_steps = {}
    for s in steps:
        if is_edit(s):
            edit_steps.setdefault(s["actor"], []).append(s)
    for a, mine in edit_steps.items():
        agents[a] = Agent(a, PROMPT.format(worktree_path=root[a], instruction=sc["tasks"][mine[0]["t"]]))
        delivered.add(mine[0]["t"])
        for s in mine:  # based_on 0 means the engineer viewed the initial state before it began
            p = s["path"]
            if s.get("based_on") == 0 and p in sc["repo"]["files"]:
                args = {"command": "view", "path": f"{root[a]}/{p}"}
                agents[a].observe(args, tool(a, 0, "file_editor", args))

    def step(s):
        t, a, op = s["t"], s["actor"], s["op"]
        p = s.get("path")
        if op == "read" and a in agents:
            args = {"command": "view", "path": f"{root[a]}/{p}"}
            agents[a].observe(args, tool(a, t, "file_editor", args))
        elif is_edit(s):
            if t not in delivered:
                agents[a].say(FOLLOWUP.format(instruction=sc["tasks"][t]))
                delivered.add(t)
            with operations.request(s) as event:
                if op == "call":
                    event["dispatched"] = True
                    args = {"command": "str_replace", "path": f"{root[a]}/{p}",
                            "old_str": s["args"]["old"], "new_str": s["args"]["new"]}
                    event["result"] = tool(a, t, "file_editor", args)
                    event["completed"] = True
                else:
                    event["dispatched"] = True
                    put(wt[a], s["real"], s["content"])
                    event.update(completed=True, result="worktree write", content=s["content"])
                    res["writes"].append(t)
                    agents[a].say(f"Your scheduled write to {p} completed with this content.\n{s['content']}")
        elif op == "call":
            with operations.request(s) as event:
                event["dispatched"] = True
                event["matches"] = search_files(files(wt[a]), s["args"]["query"])
                event["completed"] = True
        elif op == "external_edit":
            put(main, s["real"], s["content"])
        elif op == "commit":
            git(wt[a], "add", *[sc["real"][q] for q in s["paths"]])
            git(wt[a], "commit", "-m", s["message"])
        elif op == "checkout":
            git(wt[a], "checkout", "-f", "-B", s["ref"])  # the ref is created when absent
        elif op == "revert":
            snap = snaps[(a, s["to_step"])]
            for q in files(wt[a]):
                if q not in snap:
                    (wt[a] / q).unlink()
            for q, c in snap.items():
                put(wt[a], q, c)
        elif op == "land":
            merge(a, t)  # blob_copy has no CAID equivalent, the only way into main is a git merge
        if needs_snap and a in wt:
            snaps[(a, t)] = files(wt[a])
        if a in last and t == last[a] and a not in lands:
            merge(a, t)  # an engineer without a land step is merged when it finishes

    for s in scheduled_steps(steps, res):
        with tr.span("TASK", f"t={s['t']} {s['actor']} {s['op']} {s.get('path', '')}".strip(), t=s["t"], actor=s["actor"], op=s["op"], path=s.get("path"), note=s.get("note")) as at:
            step(s)
            at["files"] = files(main)  # workspace after the step, for the viewer
    head = read_head(main)
    out = {"files": files(main), "head": head, "detected": res["detected"], "notified": sorted(res["notified"]),
           "conflicts": res["conflicts"], "duplicates": operations.duplicates, "operations": operations.events,
           "integrations": integrations, "repairs": repairs,
           "edits_before_detection": len(res["writes"]) if edits_at_detection is None else edits_at_detection}
    return out
