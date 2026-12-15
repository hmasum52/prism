"""State store of Prism. It holds a version for every file, the edit intent that sessions declared and the edit log.
A version starts at 1 for a file found at startup and goes up by one for every validated write or out of band change.
The stored digest lets the coordinator notice a change that did not come through a session, such as an editor or a user."""
import hashlib


def digest(content):
    return hashlib.sha256(content.encode()).hexdigest()


class State:
    def __init__(self, files):
        self.version = {p: 1 for p in files}
        self.digest = {p: digest(c) for p, c in files.items()}
        self.by = {}  # last modifier of each file
        self.intent = {}  # actor to the set of paths it declared
        self.log = []  # one entry per version bump, in order

    def record(self, t, actor, path, content, kind):
        """A new version of path exists. kind is write for a validated write and external for a change found on disk."""
        self.version[path] = self.version.get(path, 0) + 1
        self.digest[path] = digest(content)
        self.by[path] = actor
        self.log.append({"seq": len(self.log) + 1, "t": t, "actor": actor, "path": path, "version": self.version[path],
                         "sha256": self.digest[path], "kind": kind})

    def declare(self, actor, paths):
        """Replace the actor's declared scope and report overlaps with the new scope."""
        scope = self.intent[actor] = set(paths)
        return {b: sorted(scope & mine) for b, mine in self.intent.items() if b != actor and scope & mine}

    def drifted(self, disk):
        """The paths in disk (path to content) whose content differs from the stored digest, plus files not seen before."""
        return [p for p, c in disk.items() if self.digest.get(p) != digest(c)]
