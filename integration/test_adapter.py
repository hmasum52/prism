"""Deterministic tests for the shared Prism coordinator."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from integration.adapter import Coordinator, IntegrationError, git
from shared.tracer import Tracer


class AdapterSmoke(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.coordinator = Coordinator(directory, {"dep.py": "VALUE=1\n", "target.py": "VALUE=0\n"},
                                       Tracer(directory / "trace.jsonl"))
        self.coordinator.open_session("A")
        self.coordinator.open_session("B")

    def test_stale_dependency_requires_a_new_read(self):
        coord = self.coordinator
        coord.view("A", "dep.py")
        coord.view("A", "target.py")
        coord.view("B", "dep.py")
        self.assertIsNone(coord.propose("B", 1, "dep.py", "VALUE=2\n", coord.seen["B", "dep.py"]))
        repeated = {"command": "str_replace", "path": "target.py", "old_str": "VALUE=0", "new_str": "VALUE=1"}
        for step in (2, 3):
            out = coord.editor("A", step, repeated)
            self.assertIn("Stale dependencies. dep.py", out)
            self.assertNotIn("Send your edit again", out)
            self.assertEqual(coord.state.version["target.py"], 1)
            self.assertEqual(coord.seen["A", "dep.py"][1], 1)
        self.assertEqual(coord.view("A", "dep.py"), "VALUE=2\n")
        fresh = {**repeated, "new_str": "VALUE=2"}
        self.assertIn("has been edited", coord.editor("A", 4, fresh))
        self.assertEqual((coord.main / "target.py").read_text(), "VALUE=2\n")

    def test_a_rejected_edit_can_be_sent_again_but_a_rejected_write_cannot(self):
        coord = self.coordinator
        for command, args, accepted in (("str_replace", {"old_str": "B=0", "new_str": "B=1"}, True),
                                        ("write", {"file_text": "A=0\nB=1\n"}, False)):
            with self.subTest(command=command):
                path = f"{command}.py"
                for reads in coord.reads.values():
                    reads.clear()  # the first case must not leave stale dependencies for the second
                coord.editor("A", 1, {"command": "write", "path": path, "file_text": "A=0\nB=0\n"})
                coord.view("B", path)
                coord.view("A", path)
                coord.editor("A", 2, {"command": "str_replace", "path": path, "old_str": "A=0", "new_str": "A=1"})
                late = {"command": command, "path": path, **args}
                self.assertIn("WRITE REJECTED", coord.editor("B", 3, late))
                self.assertEqual("WRITE REJECTED" not in coord.editor("B", 4, late), accepted)
                self.assertEqual((coord.main / path).read_text(), "A=1\nB=1\n" if accepted else "A=1\nB=0\n")

    def test_failed_git_commit_restores_checkout_index_and_state(self):
        coord = self.coordinator
        for actor in ("A", "B"):
            coord.view(actor, "target.py")
        start = git(coord.main, "rev-parse", "HEAD")

        def fail_commit(root, *args):
            return (1, "") if args[0] == "commit" else git(root, *args)

        edit = {"command": "str_replace", "path": "target.py", "old_str": "VALUE=0", "new_str": "VALUE=2"}
        with mock.patch.object(coord, "git", fail_commit):
            with self.assertRaisesRegex(IntegrationError, "Git commit failed"):
                coord.editor("A", 1, edit)
        self.assertEqual(git(coord.main, "rev-parse", "HEAD"), start)
        self.assertEqual(git(coord.main, "status", "--porcelain"), (0, ""))
        self.assertEqual((coord.main / "target.py").read_text(), "VALUE=0\n")
        self.assertEqual((coord.worktrees["A"] / "target.py").read_text(), "VALUE=0\n")
        self.assertEqual(coord.state.version["target.py"], 1)
        self.assertEqual(coord.state.log, [])
        self.assertEqual(coord.drain_notices("B"), [])
        self.assertIn("has been edited", coord.editor("A", 2, edit))

    def test_editor_rejects_paths_outside_the_worktree(self):
        coord = self.coordinator
        for path in ("../main/target.py", "/target.py", ".git/config", "nested/../target.py"):
            with self.subTest(path=path):
                out = coord.editor("A", 1, {"command": "view", "path": path})
                self.assertIn("inside the session worktree", out)
        self.assertEqual(coord.reads["A"], set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
