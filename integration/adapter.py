"""Prism worktree coordination shared by fixture replay and live integrations."""
import difflib
import os
import subprocess
from pathlib import PurePosixPath
from threading import RLock

from integration.state import State, digest
from shared.tools import cat_n, edit_content


REPOSITORY_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                  "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"}
ENV = {k: v for k, v in os.environ.items() if k.upper() not in REPOSITORY_ENV}
ENV.update(GIT_AUTHOR_NAME="prism", GIT_AUTHOR_EMAIL="prism@x",
           GIT_COMMITTER_NAME="prism", GIT_COMMITTER_EMAIL="prism@x")


def git(cwd, *args):
    result = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True,
                            text=True, encoding="utf-8", timeout=30)
    return result.returncode, result.stdout.strip()


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes().decode()
            for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts}


def put(root, path, content):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content.encode())


def managed_path(root, path):
    relative = PurePosixPath(path)
    if (relative.is_absolute() or not relative.parts or "\\" in path or ":" in path
            or any(part == ".." or part.casefold() == ".git" or part.endswith((".", " "))
                   for part in relative.parts)):
        raise ValueError("Use a file path inside the session worktree.")
    candidate = root.joinpath(*relative.parts)
    if candidate.resolve() != candidate:
        raise ValueError("Use a file path without symbolic links.")
    return relative.as_posix()


def apply_edits(path, old, edits):
    """Apply a list of oldText and newText replacements, keeping CRLF line endings. Returns (content, error)."""
    if not isinstance(edits, list) or not edits or not all(isinstance(e, dict) for e in edits):
        return None, "Parameter edits must be a non-empty list of oldText and newText pairs."
    crlf, content = "\r\n" in old, old.replace("\r\n", "\n")
    for edit in edits:  # ponytail: applied in order, pi matches every oldText against the original file
        pair = {key: value.replace("\r\n", "\n") if isinstance(value, str) else value
                for key, value in (("old_str", edit.get("oldText")), ("new_str", edit.get("newText")))}
        content, error = edit_content({"command": "str_replace", "path": path, **pair}, content)
        if error:
            return None, error
    return (content.replace("\n", "\r\n") if crlf else content), None


class IntegrationError(RuntimeError):
    pass


class Coordinator:
    def __init__(self, directory, initial, tracer, *, git_runner=git, on_notice=None, active=None, repo=None):
        """With repo, sessions share that existing checkout. Otherwise a new repository is built from initial."""
        self.shared = repo is not None
        self.main = repo.resolve() if self.shared else directory.resolve() / "main"
        if not self.shared:
            self.main.mkdir()
        self.git = git_runner
        self.tracer = tracer
        self.lock = RLock()
        self.on_notice = on_notice
        self.active = active
        self.worktrees, self.reads, self.notices, self.seen = {}, {}, {}, {}
        self.state = State(initial)
        self.metrics = {"detected": None, "notified": set(), "conflicts": 0, "writes": [], "edits": None}
        self.repairs = []
        self.broken = False
        if self.shared:
            self._git(self.main, "rev-parse", "HEAD")  # publication needs a repository with a commit
            return
        self._git(self.main, "init", "-b", "main")
        self._git(self.main, "config", "core.autocrlf", "false")
        self._git(self.main, "config", "commit.gpgSign", "false")
        self._git(self.main, "config", "core.hooksPath", str(directory.resolve() / "hooks"))
        for path, content in initial.items():
            put(self.main, managed_path(self.main, path), content)
        self._git(self.main, "add", "-A")
        self._git(self.main, "commit", "--allow-empty", "-m", "init")

    def _git(self, cwd, *args):
        status, output = self.git(cwd, *args)
        if status:
            raise IntegrationError(f"Git {args[0]} failed with exit code {status}")
        return output

    def open_session(self, actor, *, initial=None):
        with self.lock:
            if actor in self.worktrees or not actor or not actor.replace("_", "").replace("-", "").isalnum():
                raise ValueError("Use a unique session name with letters, numbers, underscores or hyphens.")
            worktree = self.main if self.shared else self.main.parent / f"wt_{actor}"
            if not self.shared:
                self._git(self.main, "worktree", "add", "-b", f"agent_{actor}", worktree)
            self.worktrees[actor] = worktree
            self.reads[actor] = set()
            self.notices[actor] = []
            if initial is not None:
                self.seen.update({(actor, p): (content, 1) for p, content in initial.items()})
            return worktree

    def close_session(self, actor):
        with self.lock:
            for table in (self.worktrees, self.reads, self.notices, self.state.intent):
                table.pop(actor, None)
            self.seen = {key: value for key, value in self.seen.items() if key[0] != actor}

    def _refresh(self, path):
        """Record a change made to one file of a shared checkout outside Prism, for example through bash."""
        content = self._content(path)
        if path not in self.state.version and not any(path in reads for reads in self.reads.values()):
            if content is not None:  # first sight of an existing file is its version 1, not a change
                self.state.version[path], self.state.digest[path] = 1, digest(content)
        elif (None if content is None else digest(content)) != self.state.digest.get(path):
            self.state.record(0, "external", path, content, "external")
            self._announce(0, "external", path)

    def drain_notices(self, actor):
        with self.lock:
            pending, self.notices[actor] = self.notices[actor], []
            return pending

    def _mark(self, t):
        if self.metrics["detected"] is None:
            self.metrics["detected"] = t
            self.metrics["edits"] = len(self.metrics["writes"])

    def _notify(self, t, actor, text, reason, path):
        with self.tracer.span("NOTIFY", f"notify {actor}", actor=actor, t=t, reason=reason,
                              path=path, outcome=f"notified {actor}"):
            self.metrics["notified"].add(actor)
            self._mark(t)
            if self.on_notice is None:
                self.notices[actor].append(text)
            else:
                self.on_notice(actor, text)

    def declare(self, actor, t, paths):
        with self.lock:
            scope = [managed_path(self.worktrees[actor], path) for path in paths]
            overlaps = self.state.declare(actor, scope)
            for other, shared in overlaps.items():
                names = ", ".join(shared)
                message = (f"Overlap notice. {actor} and {other} both declared that they will edit {names}. "
                           "Agree on a split before writing and keep both sides' work.")
                for who in (other, actor):
                    self._notify(t, who, message, "declared intent", ",".join(shared))
            return overlaps

    def _announce(self, t, by, path):
        version = self.state.version[path]
        label = "an outside editor" if by == "external" else by
        for actor, reads in self.reads.items():
            if actor == by or (self.active is not None and not self.active(actor, t)):
                continue
            if path in reads and self.seen[actor, path][1] != version:
                prior = self.seen[actor, path][1]
                self._notify(t, actor, f"Overlap notice. {path} changed to v{version} by {label} after you read v{prior}. "
                             "A write that builds on your earlier view will be rejected.", "stale read", path)
            elif path in self.state.intent.get(actor, ()):
                self._notify(t, actor, f"Overlap notice. {label} changed {path} to v{version}, a file you declared you would edit.",
                             "declared intent", path)

    def sync(self, t):
        """Record outside changes at a replay step boundary."""
        with self.lock:
            now = files(self.main)
            for path in self.state.drifted(now):
                with self.tracer.span("COORD", f"out of band change {path}", actor="external",
                                      path=path, decision="observe") as span:
                    self.state.record(t, "external", path, now.get(path), "external")
                    span["new_version"] = self.state.version[path]
                    self._announce(t, "external", path)

    def _content(self, path):
        file = self.main / path
        return file.read_bytes().decode() if file.is_file() else None

    def view(self, actor, path):
        with self.lock:
            path = managed_path(self.worktrees[actor], path)
            managed_path(self.main, path)
            if self.shared:
                self._refresh(path)
            content = self._content(path)
            self.seen[actor, path] = (content, self.state.version.get(path, 0))
            self.reads[actor].add(path)
            if content is not None and not self.shared:
                put(self.worktrees[actor], path, content)
            return content

    def _commit(self, actor, t, path, content):
        """Publish one file or restore the original checkout and index."""
        if self.broken:
            raise IntegrationError("The publisher requires recovery after an earlier Git failure")
        self._git(self.main, "diff", "--cached", "--quiet")
        before = self._git(self.main, "rev-parse", "HEAD")
        targets = list(dict.fromkeys((self.main / path, self.worktrees[actor] / path)))
        originals = [p.read_bytes() if p.is_file() else None for p in targets]
        try:
            for target in targets:
                put(target.parent, target.name, content)
            self._git(self.main, "add", "--", path)
            self._git(self.main, "commit", "--allow-empty", "-m", f"{actor} writes {path} at step {t}")
        except (IntegrationError, OSError, subprocess.SubprocessError):
            try:
                if self._git(self.main, "rev-parse", "HEAD") != before:
                    raise IntegrationError("HEAD moved during a failed publication")
                self._git(self.main, "reset", "--quiet", before, "--", path)
                for target, original in zip(targets, originals, strict=True):
                    if original is None:
                        target.unlink(missing_ok=True)
                    else:
                        target.write_bytes(original)
            except (IntegrationError, OSError, subprocess.SubprocessError) as error:
                self.broken = True
                raise IntegrationError("Could not restore the publisher after a failed commit") from error
            raise
        try:
            return self._git(self.main, "rev-parse", "HEAD")
        except (IntegrationError, OSError, subprocess.SubprocessError):
            self.broken = True
            raise

    def propose(self, actor, t, path, content, snapshot, *, command="write", replay=False):
        """Return the rejection observation or publish the proposal under the lock."""
        with self.lock:
            path = managed_path(self.worktrees[actor], path)
            managed_path(self.main, path)
            if (self.main / path).is_dir() or (self.worktrees[actor] / path).is_dir():
                raise IntegrationError("Publication requires a file path")
            if self.shared:
                for read in sorted(self.reads[actor] | {path}):
                    self._refresh(read)
            base, expected = snapshot
            current = self.state.version.get(path, 0)
            stale = [(p, self.seen[actor, p][1], self.state.version.get(p, 0))
                     for p in sorted(self.reads[actor] - {path})
                     if self.seen[actor, p][1] != self.state.version.get(p, 0)]
            with self.tracer.span("COORD", f"write check {path}", actor=actor, t=t, path=path,
                                  expected_version=expected, current_version=self.state.version.get(path)) as check:
                if current != expected or stale:
                    check.update(decision="reject", target_conflict=current != expected,
                                 stale_files=[p for p, _, _ in stale])
                else:
                    with self.tracer.span("INTEGRATE", f"integrate {path}", actor=actor, t=t, path=path) as span:
                        commit = self._commit(actor, t, path, content)
                        self.state.record(t, actor, path, content, "write")
                        version = self.state.version[path]
                        self.seen[actor, path] = (content, version)
                        self.reads[actor].add(path)
                        self.state.intent.get(actor, set()).discard(path)
                        self.metrics["writes"].append(t)
                        for repair in reversed(self.repairs):
                            if (repair["actor"], repair["t"], repair["path"]) == (actor, t, path):
                                repair["resolved"] = True
                                break
                        span.update(version=version, commit=commit, outcome=f"{path} v{version} into main")
                        self._announce(t, actor, path)
                    check.update(decision="accept", new_version=version)
                    return None
            return self._reject(actor, t, path, command, base, current, current != expected, stale, replay)

    def _reject(self, actor, t, path, command, base, version, conflict, stale, replay):
        with self.tracer.span("COORD", f"reject {path}", actor=actor, t=t, path=path, notified=actor) as span:
            current = self._content(path)
            if not any((r["actor"], r["t"], r["path"]) == (actor, t, path) for r in self.repairs):
                self.repairs.append({"actor": actor, "t": t, "path": path, "resolved": False})
            parts = [f"WRITE REJECTED on {path} ({command})."]
            if conflict:
                diff = "".join(difflib.unified_diff((base or "").splitlines(True), (current or "").splitlines(True),
                                                    fromfile=f"{path} (your base)", tofile=f"{path} (current)"))
                parts += [f"Target conflict. The file is now at v{version} and was last modified by {self.state.by.get(path)}. "
                          "This unified diff shows what changed since you last read it.", f"```diff\n{diff}\n```"]
            if stale:
                parts.append("Stale dependencies. " + ", ".join(
                    f"{p} (v{old} to v{new} by {self.state.by.get(p)})" for p, old, new in stale) + ".")
                parts.append("View each stale dependency before retrying.")
            # A text edit only touches the text it matches, so it may be sent again. A whole file write
            # repeated as it was would erase the other change, so it still needs a new view.
            resend = not replay and not stale and command in ("str_replace", "edit")  # stale files must be viewed first
            if resend:
                parts.append("Send your edit again if it still applies to the content below, or revise it first.")
            else:
                if not replay:
                    parts.append("View the target again and revise your edit before retrying.")
                parts.append("Review the changed file and revise your change. Do NOT re-issue the same write verbatim.")
            parts.append(f"\nFull current content of {path} at v{version} follows.\n{current or ''}")
            if (replay or resend) and current is not None:
                self.view(actor, path)
            self.metrics["conflicts"] += 1
            self.metrics["notified"].add(actor)
            self._mark(t)
            span.update(detected_at=self.metrics["detected"], stale_dependencies=[p for p, _, _ in stale])
            return "\n".join(parts)

    def editor(self, actor, t, args, *, label=None, replay=False):
        with self.lock:
            if not isinstance(args.get("path"), str) or not isinstance(args.get("command"), str):
                return "Specify a file path and an editor command."
            try:
                path = managed_path(self.worktrees[actor], args["path"])
                managed_path(self.main, path)
            except ValueError as error:
                return f"Error. {error}"
            shown, command = label or path, args["command"]
            missing = f"The path {shown} does not exist. Please provide a valid path."
            if (self.main / path).is_dir() or (self.worktrees[actor] / path).is_dir():
                return f"Use a text file path for {shown}."
            if command == "view":
                content = self.view(actor, path)
                if content is None:
                    return missing
                head, *body = cat_n(f"{shown} (v{self.seen[actor, path][1]})", content).splitlines(True)
                start = max((args.get("offset") or 1) - 1, 0)
                return head + "".join(body[start:start + args["limit"] if args.get("limit") else None])
            if command not in ("create", "str_replace", "insert", "write", "edit"):
                return f"Error, unknown command {command}."
            if command == "write" and path not in self.reads[actor] and not (self.main / path).exists():
                self.view(actor, path)  # a new file has nothing to read first
            if not replay and path not in self.reads[actor]:
                return f"View {shown} before editing it."
            snapshot = self.seen.get((actor, path), (None, 0))
            if command in ("create", "write"):
                content = args.get("file_text")
                if not isinstance(content, str):
                    return f"Parameter file_text must be a string for command {command}."
                if command == "create" and snapshot[0] is not None:
                    return f"File already exists at {shown}. Use an edit command."
            else:
                if replay and snapshot[0] is None:
                    self.view(actor, path)
                    snapshot = self.seen[actor, path]
                if snapshot[0] is None:
                    return missing
                if command == "edit":
                    content, error = apply_edits(shown, snapshot[0], args.get("edits"))
                else:
                    content, error = edit_content({**args, "path": shown}, snapshot[0])
                if error:
                    return error
            rejection = self.propose(actor, t, path, content, snapshot, command=command, replay=replay)
            if rejection:
                return rejection
            if command == "create":
                return f"File created successfully at {shown}"
            if command == "write":
                return f"Successfully wrote {shown}"
            return f"The file {shown} has been edited. " + cat_n(shown, content)
