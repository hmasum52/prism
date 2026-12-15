"""STORM baseline. All sessions share one workspace. A coordinator keeps an integer version per file that only its own writes advance.
Each session remembers the version and content it last viewed or wrote. A write is rejected when the target moved past that version
or when any other file in the session read set moved. The rejected session is shown a diff and the current file and replans.
Each engineer is a tool using agent. Source mechanism, RISE-X-Lab/STORM software-agent-sdk multiagent_sync manager.py (write_file, _check_snapshot)
and mgr_tools.py (executor and rejection text). Prompt text follows STORM/prompts/commit0.yaml and mgr_tools._build_coord_note."""
import difflib, os, subprocess, tempfile
from pathlib import Path
from shared.tools import Agent, cat_n, edit_content, listing, locate
from replay import Operations, is_edit, read_head, scheduled_steps, search_files

ENV = {**os.environ, "GIT_AUTHOR_NAME": "storm", "GIT_AUTHOR_EMAIL": "storm@x", "GIT_COMMITTER_NAME": "storm", "GIT_COMMITTER_EMAIL": "storm@x"}

# Adapted from the STORM subagent_prompt. The commit0 specific parts (stubs, test command, function list) are dropped because scenarios have no tests.
PROMPT = """You are a software engineer working on a code repository in a group, you are responsible for the changes that are instructed by your manager.

Do not change the names of existing functions or classes, as they may be referenced from other code like unit tests, etc. Do not comment out any existing code.
When you generate code, you must maintain the original formatting of the existing code (such as whitespaces), otherwise we will not be able to search/replace blocks for code modifications.

Important rules --- Shared Workspace:
Your workspace is {worktree_path}. ALL engineers on your team share this SAME directory. DO NOT modify files that belong to other engineers. Only edit the specific files assigned to you below. Check before modifying any file to make sure another engineer hasn't already changed it.

SCOPE DISCIPLINE: You are ONLY responsible for the task listed below. Do not touch, work around, or investigate code outside your assignment.

Multi-agent coordination: Every edit you make MUST include a one-line comment in the form `# {engineer_id}: <short intent>` IMMEDIATELY above the block you added or changed — this is how other agents know the block is yours. If you see `# <other-engineer-id>: ...` comments, preserve both the comment and the block below it unless your task explicitly requires changing them. Use `#` for Python, `//` for JS/Go/Java. One comment per logical change.

Here is your task assigned by the manager:
{instruction}

Do NOT commit — the manager will review your changes and commit on your behalf. When you are done, reply without calling a tool."""
FOLLOWUP = "Here is your next task from the manager:\n\n{instruction}"
# Verbatim from mgr_tools._build_coord_note, which STORM appends to the engineer system prompt
COORD_NOTE = """

# === MULTI-AGENT WORKSPACE RULES (read carefully — this changes your behavior) ===

You are acting as `{agent_id}`. Other agents (different agent ids) are
editing these same files concurrently. Follow BOTH rules below on EVERY
edit.

## RULE 1 — REQUIRED: annotate every edit with an intent comment

Whenever you add, modify, or extend any block of code (whether with
str_replace, create, or insert), you MUST include an intent comment line
using the file's native comment syntax. Exact format:

    # {agent_id}: <one-line description of what this block accomplishes>

Place it on the line immediately BEFORE the block it describes.

Example — if your task is "Add input validation to add()", a correct edit's
`new_str` looks like this:

    # {agent_id}: validate numeric inputs before summing
    def add(a, b):
        if not isinstance(a, (int, float)):
            raise TypeError("a must be numeric")
        if not isinstance(b, (int, float)):
            raise TypeError("b must be numeric")
        return a + b

Use `#` for Python/Shell/YAML/Ruby, `//` for C/JS/TS/Go/Java/Rust.
One comment per logical change — do NOT annotate every line.

## RULE 2 — REQUIRED: preserve annotations from OTHER agents

When viewing code, you will see comment lines like:

    # agent-X: <intent>
    <block>

If the agent id in the comment is NOT `{agent_id}`, that block belongs to
another agent's task. You MUST preserve it verbatim unless your own task
explicitly requires changing it. If you do have to change it, update the
`# agent-X:` comment rather than deleting it silently.

If you re-edit a block YOU previously annotated, keep the comment accurate
(rewrite it if the intent evolved; do not stack multiple comments).

## Concurrency control (passive — the Manager enforces this)

- Reads return content + version. Writes require your read-baseline to
  match. If another agent wrote between your read and your write, you
  receive an error Observation containing a unified diff and the current
  content. Re-plan on the new baseline — do NOT retry the same write.
- `undo_edit` is DISABLED. To revert, use `str_replace` on current content.

The intent-comment rules (1 and 2) are your PRIMARY coordination channel
with other agents. The diff-on-conflict is only a backstop.
"""


def git(cwd, *a, index=None):
    env = {**ENV, "GIT_INDEX_FILE": str(index)} if index else ENV
    r = subprocess.run(["git", *a], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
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
    root = f"/workspace/{sc['id']}"  # fixed text so prompts and cache keys do not depend on the temp folder
    ws = Path(tmp) / "ws"
    ws.mkdir()
    git(ws, "init", "-b", "main")
    git(ws, "config", "core.autocrlf", "false")
    for p, c in sc["repo"]["files"].items():
        put(ws, p, c)
    git(ws, "add", "-A")
    git(ws, "commit", "-m", "init")
    version = {p: 1 for p in sc["repo"]["files"]}  # coordinator state, files found at startup start at version 1
    by = {}  # last modifier of each file
    cache = {}  # (actor, path) to (content, version), the read set of a session
    idx, snaps, agents, delivered = {}, {}, {}, set()
    history, repairs = {}, []
    operations = Operations(llm.tracer)
    res = {"detected": None, "notified": set(), "conflicts": 0, "writes": []}
    edits_at_detection = None
    needs_snap = any(s["op"] == "revert" for s in steps)
    per_session = sc["repo"]["git"].get("index") == "per-session"
    tr = llm.tracer

    def disk(p):
        f = ws / alias(p)
        return f.read_bytes().decode() if f.is_file() else None

    def view(a, p):
        c = disk(p)
        if c is not None:
            cache[(a, p)] = (c, version.setdefault(p, 1))
        return c

    def check_write(a, p, content, expected, t):
        """Manager.write_file. Returns None when accepted, else (target conflict, stale files)."""
        stale = [(q, v, version[q]) for (b, q), (_, v) in cache.items() if b == a and q != p and q in version and version[q] != v]
        # a path the coordinator does not track yet only meets the read set check, a create sends expected version 0 and fails on a tracked path
        conflict = p in version and version[p] != expected
        if not conflict and not stale:
            put(ws, alias(p), content)
            version[p] = version.get(p, 0) + 1
            by[p] = a
            cache[(a, p)] = (content, version[p])
            res["writes"].append(t)
            if repairs and (repairs[-1]["actor"], repairs[-1]["t"], repairs[-1]["path"]) == (a, t, p):
                repairs[-1]["resolved"] = True
            return None
        return conflict, stale

    def coord_write(a, p, content, expected, t):
        with tr.span("COORD", f"write check {p}", actor=a, path=p, expected_version=expected, current_version=version.get(p)) as c:
            bad = check_write(a, p, content, expected, t)
            c["decision"] = "reject" if bad else "accept"
            if bad:
                c.update(target_conflict=bad[0], stale_files=[q for q, _, _ in bad[1]])
            else:
                c["new_version"] = version[p]
            return bad

    def reject(a, p, cmd, bad, t):
        with tr.span("COORD", f"reject {p}", actor=a, notified=a) as c:
            out = reject_text(a, p, cmd, bad, t)
            c.update(detected_at=res["detected"], cache_refreshed_to_version=version.get(p), stale_dropped=[q for q, _, _ in bad[1]])
            return out

    def reject_text(a, p, cmd, bad, t):
        """The rejection observation of mgr_tools._conflict_diff. Reservations are not modeled, the retry follows at once."""
        nonlocal edits_at_detection
        conflict, stale = bad
        base, cur, cv = cache.get((a, p), ("", 0))[0] or "", disk(p) or "", version.get(p, 0)
        if not repairs or (repairs[-1]["actor"], repairs[-1]["t"], repairs[-1]["path"]) != (a, t, p):
            repairs.append({"actor": a, "t": t, "path": p, "resolved": False})
        parts = [f"WRITE REJECTED on {p} ({cmd})."]
        if conflict:
            diff = "".join(difflib.unified_diff(base.splitlines(True), cur.splitlines(True), fromfile=f"{p} (your base)", tofile=f"{p} (current)"))
            parts += [f"Target conflict: file is now at v{cv} (last modified by {by.get(p)}). Unified diff showing what changed since you last read this file:", f"```diff\n{diff}\n```"]
        if stale:
            parts.append("Stale dependencies: " + ", ".join(f"{q}(v{e}->v{c} by {by.get(q)})" for q, e, c in stale) + ".")
        parts += ["Re-view the changed file(s) and replan. Do NOT re-issue the same write verbatim.", f"\nFull current content of {p} (v{cv}):\n{cur}"]
        for q, _, _ in stale:
            cache.pop((a, q))  # stale dependencies leave the read set
        if disk(p) is not None:
            cache[(a, p)] = (cur, cv)  # the session cache is refreshed to the current file
        res["conflicts"] += 1
        res["notified"].add(a)
        if res["detected"] is None:
            res["detected"] = t
            edits_at_detection = len(res["writes"])
        return "\n".join(parts)

    def run_tool(a, t, name, args):
        cmd, shown = args["command"], args["path"]
        # the key is the path text under the root with no realpath step, so link/x and real/x stay two keys, like _normalize_path
        p, f = locate(ws, alias, shown, root)
        missing = f"The path {shown} does not exist. Please provide a valid path."
        if name != "file_editor":
            return f"Error, unknown tool {name}."
        if p is None:
            return missing
        if f.is_dir():  # directory views list the entries and do not enter the read set
            return listing(shown, f) if cmd == "view" else f"Error, {shown} is a directory."
        if cmd == "view":
            c = view(a, p)
            return missing if c is None else cat_n(f"{shown} (v{version[p]}, multi-agent-aware)", c)
        if cmd == "create":
            if args.get("file_text") is None:
                return "Parameter `file_text` is required for command create."
            bad = coord_write(a, p, args["file_text"], 0, t)  # create always sends expected version 0
            return reject(a, p, cmd, bad, t) if bad else f"File created successfully at: {shown}"
        if cmd in ("str_replace", "insert"):
            if cache.get((a, p), (None, 0))[0] is None and view(a, p) is None:
                return missing
            base, expected = cache[(a, p)]
            new, err = edit_content(args, base)  # applied to the cached content, which may be stale
            if err:
                return err
            bad = coord_write(a, p, new, expected, t)
            return reject(a, p, cmd, bad, t) if bad else f"The file {shown} has been edited. " + cat_n(shown, new)
        return f"Error, unknown command {cmd}."

    def tool(a, t, name, args):
        with tr.span("TOOL", f"{args['command']} {args['path'].rsplit('/', 1)[-1]}", actor=a, t=t, args=args) as at:
            out = run_tool(a, t, name, args)
            at.update(rejected=out.startswith("WRITE REJECTED"), result=out)
            return out

    edit_steps = {}
    for s in steps:
        if is_edit(s):
            edit_steps.setdefault(s["actor"], []).append(s)
    for a, mine in edit_steps.items():
        agents[a] = Agent(a, PROMPT.format(worktree_path=root, engineer_id=a, instruction=sc["tasks"][mine[0]["t"]]), system=COORD_NOTE.replace("{agent_id}", a))
        delivered.add(mine[0]["t"])
        for s in mine:  # based_on 0 means the engineer viewed the initial state before it began
            p = s["path"]
            if s.get("based_on") == 0 and p in sc["repo"]["files"] and (a, p) not in cache:
                args = {"command": "view", "path": f"{root}/{p}"}
                agents[a].observe(args, tool(a, 0, "file_editor", args))

    def recover(s, observation):
        a, t, p = s["actor"], s["t"], s["path"]
        proposed = s["content"] if s["op"] == "write" else s["args"]
        agents[a].say(f"Your scheduled write to {p} proposed this content.\n{proposed}\n{observation}")
        agents[a].run(llm, lambda name, args: tool(a, t, name, args), why="write recovery")

    def scripted_write(s, event):
        a, t, p = s["actor"], s["t"], s["path"]
        content = s["content"]
        event.update(dispatched=True, content=content)
        if s.get("tool") == "shell":
            put(ws, alias(p), content)
            res["writes"].append(t)
            event.update(completed=True, result="unmediated shell write")
            return
        origin = s.get("based_on")
        if origin == 0:
            base = sc["repo"]["files"].get(alias(p))
            cached = (base, int(base is not None))
        elif origin is not None:
            cached = history[origin, alias(p)]
        else:
            if (a, p) not in cache:
                view(a, p)
            cached = cache.get((a, p), (None, 0))
        cache[a, p] = cached
        bad = coord_write(a, p, content, cached[1], t)
        event.update(completed=True, expected_version=cached[1], result="rejected" if bad else "accepted")
        if bad:
            observation = reject(a, p, "write", bad, t)
            recover(s, observation)
        else:
            agents[a].say(f"Your scheduled write to {p} was accepted at version {version[p]}.\n{content}")

    def step(s):
        t, a, op = s["t"], s["actor"], s["op"]
        p = s.get("path")
        if per_session and a not in idx:
            idx[a] = Path(tmp) / f"index_{a}"
            git(ws, "read-tree", "HEAD", index=idx[a])
        if op == "read":
            args = {"command": "view", "path": f"{root}/{p}"}
            out = tool(a, t, "file_editor", args)
            if a in agents:
                agents[a].observe(args, out)
            if disk(p) is None:
                cache[a, p] = (None, 0)
        elif is_edit(s):
            if t not in delivered:
                agents[a].say(FOLLOWUP.format(instruction=sc["tasks"][t]))
                delivered.add(t)
            with operations.request(s) as event:
                if op == "call":
                    event["dispatched"] = True
                    args = {"command": "str_replace", "path": f"{root}/{p}",
                            "old_str": s["args"]["old"], "new_str": s["args"]["new"]}
                    event["result"] = tool(a, t, "file_editor", args)
                    event["completed"] = True
                    if event["result"].startswith("WRITE REJECTED"):
                        recover(s, event["result"])
                else:
                    scripted_write(s, event)
        elif op == "call":
            with operations.request(s) as event:
                event["dispatched"] = True
                event["matches"] = search_files(files(ws), s["args"]["query"])
                event["completed"] = True
        elif op == "external_edit":
            put(ws, s["real"], s["content"])  # not seen by the coordinator, no version change
        elif op == "commit":  # git is not mediated by the coordinator
            ix = idx.get(a)
            git(ws, "add", *[sc["real"][q] for q in s["paths"]], index=ix)
            git(ws, "commit", "-m", s["message"], index=ix)
        elif op == "checkout":
            git(ws, "checkout", "-f", "-B", s["ref"])  # not mediated, discards uncommitted changes of every session
        elif op == "revert":
            snap = snaps[s["to_step"]]  # whole_worktree scope covers the one shared workspace, not mediated
            for q in files(ws):
                if q not in snap:
                    (ws / q).unlink()
            for q, c in snap.items():
                put(ws, q, c)
        # declare and land have no counterpart in STORM, all writes land at once in the shared workspace
        if needs_snap:
            snaps[t] = files(ws)
        if p and (op == "read" or is_edit(s)):
            history[t, alias(p)] = cache.get((a, p), (None, 0))

    for s in scheduled_steps(steps, res):
        with tr.span("TASK", f"t={s['t']} {s['actor']} {s['op']} {s.get('path', '')}".strip(), t=s["t"], actor=s["actor"], op=s["op"], path=s.get("path"), note=s.get("note")) as at:
            step(s)
            at["files"] = files(ws)  # workspace after the step, for the viewer
    head = read_head(ws)
    out = {"files": files(ws), "head": head, "detected": res["detected"], "notified": sorted(res["notified"]),
           "conflicts": res["conflicts"], "duplicates": operations.duplicates, "operations": operations.events,
           "repairs": repairs, "integrations": [],
           "edits_before_detection": len(res["writes"]) if edits_at_detection is None else edits_at_detection}
    return out
