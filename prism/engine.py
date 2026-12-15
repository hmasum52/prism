"""Prism. Every editing session works in its own git worktree. A coordinator keeps a state store with a version per file, the declared edit intent and an edit log.
Every write, whether scripted or proposed by the recovery agent, is validated against the file versions the session read and reaches main only when those versions are still current.
The affected sessions are told as soon as an overlap is visible. That can be a declared intent, a validated write or a change made outside any session.
A rejected session revises its own change with the shared recovery agent, and the revised write is validated again before it reaches main."""
import difflib, os, subprocess, tempfile
from pathlib import Path
from shared.tools import Agent, cat_n, edit_content, listing, locate
from replay import Operations, is_edit, read_head, scheduled_steps, search_files
from prism.state import State

ENV = {**os.environ, "GIT_AUTHOR_NAME": "prism", "GIT_AUTHOR_EMAIL": "prism@x", "GIT_COMMITTER_NAME": "prism", "GIT_COMMITTER_EMAIL": "prism@x"}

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
    # Outside editors have no session. They change the main checkout, which the coordinator watches.
    ext = {s["actor"] for s in steps if s["op"] == "external_edit"}
    eng = [a["id"] for a in sc["actors"] if a["id"] not in ext]
    wt, root = {}, {}
    for a in eng:  # one worktree per session, all branch from the same base commit
        wt[a] = Path(tmp) / f"wt_{a}"
        root[a] = f"/workspace/{sc['id']}_worktree_{a}"  # fixed text so prompts and cache keys do not depend on the temp folder
        git(main, "worktree", "add", "-b", f"agent_{a}", wt[a])
    last = {a: max(s["t"] for s in steps if s["actor"] == a) for a in eng if any(s["actor"] == a for s in steps)}  # a session is closed after its last step
    st = State(sc["repo"]["files"])
    # What each worktree holds, as (content, version). A worktree starts with the base files at version 1.
    seen = {(a, p): (c, 1) for a in eng for p, c in sc["repo"]["files"].items()}
    reads = {a: set() for a in eng}  # the read set of a session, files it viewed or wrote
    hist, agents, current, delivered = {}, {}, {}, set()
    snaps, repairs = {}, []
    operations = Operations(llm.tracer)
    res = {"detected": None, "notified": set(), "conflicts": 0, "writes": [], "edits": None}
    needs_snap = any(s["op"] == "revert" for s in steps)
    tr = llm.tracer

    def disk(k):
        f = main / k
        return f.read_bytes().decode() if f.is_file() else None

    def mark(t):
        if res["detected"] is None:
            res["detected"] = t
            res["edits"] = len(res["writes"])

    def notify(t, who, text, **info):
        """Tell a session about an overlap. The text joins its conversation so that a later repair has it."""
        with tr.span("NOTIFY", f"notify {who}", actor=who, t=t, outcome=f"notified {who}", **info):
            res["notified"].add(who)
            mark(t)
            if who in agents:
                agents[who].say(text)

    def announce(t, by, k):
        """A new version of k exists. Tell every other open session that read an older version or declared an intent on it."""
        label = "an outside editor" if by == "external" else by
        for b in eng:
            if b == by or last.get(b, 0) <= t:
                continue
            if k in reads[b] and seen[b, k][1] != st.version[k]:
                notify(t, b, f"Overlap notice. {k} changed to v{st.version[k]} by {label} after you read v{seen[b, k][1]}. A write that builds on your earlier view will be rejected.", reason="stale read", path=k)
            elif k in st.intent.get(b, ()):
                notify(t, b, f"Overlap notice. {label} changed {k} to v{st.version[k]}, a file you declared you would edit.", reason="declared intent", path=k)

    def sync(t):
        """Watch the main checkout like a file watcher. A change that did not come through a session becomes a new version."""
        now = files(main)
        for k in st.drifted(now):
            with tr.span("COORD", f"out of band change {k}", actor="external", path=k, decision="observe") as c:
                st.record(t, "external", k, now[k], "external")
                c["new_version"] = st.version[k]
                announce(t, "external", k)

    def view(a, k):
        c = disk(k)
        seen[a, k] = (c, st.version[k]) if c is not None else (None, 0)
        reads[a].add(k)
        if c is not None:
            put(wt[a], k, c)  # the worktree copy follows what the session viewed
        return c

    def validate(a, k, expected):
        """Returns None when the write is fresh, else (target conflict, stale files). The same two checks as STORM."""
        stale = [(q, seen[a, q][1], st.version.get(q, 0)) for q in sorted(reads[a]) if q != k and seen[a, q][1] != st.version.get(q, 0)]
        conflict = k in st.version and st.version[k] != expected
        return (conflict, stale) if conflict or stale else None

    def integrate(a, t, k, content):
        with tr.span("INTEGRATE", f"integrate {k}", actor=a, t=t, path=k) as i:
            put(wt[a], k, content)
            put(main, k, content)
            st.record(t, a, k, content, "write")
            git(main, "add", "--", k)
            git(main, "commit", "-m", f"{a} writes {k} at step {t}")
            seen[a, k] = (content, st.version[k])
            reads[a].add(k)
            st.intent.get(a, set()).discard(k)
            res["writes"].append(t)
            if repairs and (repairs[-1]["actor"], repairs[-1]["t"], repairs[-1]["path"]) == (a, t, k):
                repairs[-1]["resolved"] = True
            i.update(version=st.version[k], outcome=f"{k} v{st.version[k]} into main")
            announce(t, a, k)

    def propose(a, t, k, content, expected):
        """Every mutation goes through here. Returns None when it was integrated, else the rejection details."""
        with tr.span("COORD", f"write check {k}", actor=a, path=k, expected_version=expected, current_version=st.version.get(k)) as c:
            bad = validate(a, k, expected)
            c["decision"] = "reject" if bad else "accept"
            if bad:
                c.update(target_conflict=bad[0], stale_files=[q for q, _, _ in bad[1]])
            else:
                integrate(a, t, k, content)
                c["new_version"] = st.version[k]
            return bad

    def reject(a, k, cmd, bad, t):
        with tr.span("COORD", f"reject {k}", actor=a, notified=a) as c:
            out = reject_text(a, k, cmd, bad, t)
            c.update(detected_at=res["detected"], read_refreshed_to_version=st.version.get(k), stale_dropped=[q for q, _, _ in bad[1]])
            return out

    def reject_text(a, k, cmd, bad, t):
        """The observation of a rejected write. It carries the diff, the stale files and the current content, like the STORM rejection."""
        conflict, stale = bad
        base, cur, cv = (seen.get((a, k)) or ("", 0))[0] or "", disk(k) or "", st.version.get(k, 0)
        if not repairs or (repairs[-1]["actor"], repairs[-1]["t"], repairs[-1]["path"]) != (a, t, k):
            repairs.append({"actor": a, "t": t, "path": k, "resolved": False})
        parts = [f"WRITE REJECTED on {k} ({cmd})."]
        if conflict:
            diff = "".join(difflib.unified_diff(base.splitlines(True), cur.splitlines(True), fromfile=f"{k} (your base)", tofile=f"{k} (current)"))
            parts += [f"Target conflict. The file is now at v{cv} and was last modified by {st.by.get(k)}. This unified diff shows what changed since you last read it.", f"```diff\n{diff}\n```"]
        if stale:
            parts.append("Stale dependencies. " + ", ".join(f"{q} (v{e} to v{c} by {st.by.get(q)})" for q, e, c in stale) + ".")
        parts += ["Review the changed file and revise your change. Do NOT re-issue the same write verbatim.", f"\nFull current content of {k} at v{cv} follows.\n{cur}"]
        for q, _, _ in stale:
            reads[a].discard(q)  # stale dependencies leave the read set
        if disk(k) is not None:
            seen[a, k] = (cur, cv)
            reads[a].add(k)
            put(wt[a], k, cur)
        res["conflicts"] += 1
        res["notified"].add(a)
        mark(t)
        return "\n".join(parts)

    def run_tool(a, t, name, args):
        cmd, shown = args["command"], args["path"]
        p, f = locate(wt[a], alias, shown, root[a])
        missing = f"The path {shown} does not exist. Please provide a valid path."
        if name != "file_editor":
            return f"Error, unknown tool {name}."
        if p is None:
            return missing
        k = alias(p)
        if f.is_dir():
            return listing(shown, f) if cmd == "view" else f"Error, {shown} is a directory."
        if cmd == "view":
            c = view(a, k)
            return missing if c is None else cat_n(f"{shown} (v{st.version[k]})", c)
        if cmd == "create":
            if f.exists():
                return f"File already exists at: {shown}. Cannot overwrite files using command `create`."
            if args.get("file_text") is None:
                return "Parameter `file_text` is required for command create."
            bad = propose(a, t, k, args["file_text"], 0)  # create always expects version 0
            return reject(a, k, cmd, bad, t) if bad else f"File created successfully at: {shown}"
        if cmd in ("str_replace", "insert"):
            if seen.get((a, k), (None, 0))[0] is None and view(a, k) is None:
                return missing
            base, expected = seen[a, k]
            new, err = edit_content(args, base)  # applied to what the worktree holds, which may be stale
            if err:
                return err
            bad = propose(a, t, k, new, expected)
            return reject(a, k, cmd, bad, t) if bad else f"The file {shown} has been edited. " + cat_n(shown, new)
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
        current[a] = sc["tasks"][mine[0]["t"]]
        agents[a] = Agent(a, PROMPT.format(worktree_path=root[a], instruction=current[a]))
        delivered.add(mine[0]["t"])
        for s in mine:  # based_on 0 means the engineer viewed the initial state before it began
            k = alias(s["path"])
            if s.get("based_on") == 0 and k in sc["repo"]["files"] and k not in reads[a]:
                args = {"command": "view", "path": f"{root[a]}/{s['path']}"}
                agents[a].observe(args, tool(a, 0, "file_editor", args))

    def recover(a, t, p, proposed, observation):
        """The coordinator asks the shared recovery agent to revise the change. Its edits are validated again by the tool."""
        agents[a].say(REPAIR.format(path=p, proposed=proposed, observation=observation, instruction=current[a]))
        agents[a].run(llm, lambda name, args: tool(a, t, name, args), why="write recovery")

    def scripted_write(s, event):
        a, t, p = s["actor"], s["t"], s["path"]
        k, content, origin = alias(p), s["content"], s.get("based_on")
        event.update(dispatched=True, content=content)
        if origin == 0:
            base = sc["repo"]["files"].get(k)
            cached = (base, int(base is not None))
        elif origin is not None:
            cached = hist[origin, k]
        else:
            cached = seen.get((a, k), (None, 0))  # the last view, or what the worktree holds
        seen[a, k] = cached
        reads[a].add(k)
        bad = propose(a, t, k, content, cached[1])
        event.update(completed=True, expected_version=cached[1], result="rejected" if bad else "accepted")
        if bad:
            recover(a, t, p, content, reject(a, k, "write", bad, t))
        else:
            agents[a].say(f"Your scheduled write to {p} was accepted at version {st.version[k]}.\n{content}")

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
                if op == "call":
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
            for b, shared in st.declare(a, [alias(q) for q in s["paths"]]).items():
                text = f"Overlap notice. {a} and {b} both declared that they will edit {', '.join(shared)}. Agree on a split before writing and keep both sides' work."
                notify(t, b, text, reason="declared intent", path=",".join(shared))
                notify(t, a, text, reason="declared intent", path=",".join(shared))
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
                    bad = propose(a, t, q, c, (seen.get((a, q)) or (None, 0))[1])
                    if bad:
                        recover(a, t, q, c, reject(a, q, "revert", bad, t))
        # commit and land have no counterpart, validated writes are already committed in main. wait does nothing.
        if needs_snap and a in wt:
            snaps[(a, t)] = files(wt[a])
        sync(t)
        if p and (op == "read" or is_edit(s)):
            hist[t, alias(p)] = seen.get((a, alias(p)), (None, 0))

    for s in scheduled_steps(steps, res):
        with tr.span("TASK", f"t={s['t']} {s['actor']} {s['op']} {s.get('path', '')}".strip(), t=s["t"], actor=s["actor"], op=s["op"], path=s.get("path"), note=s.get("note")) as at:
            step(s)
            at["files"] = files(main)  # workspace after the step, for the viewer
    head = read_head(main)
    return {"files": files(main), "head": head, "detected": res["detected"], "notified": sorted(res["notified"]),
            "conflicts": res["conflicts"], "duplicates": operations.duplicates, "operations": operations.events,
            "integrations": st.log, "repairs": repairs,
            "edits_before_detection": len(res["writes"]) if res["edits"] is None else res["edits"]}
