"""Offline checks for the pi integration. None of them calls a model."""
import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError

from integration.adapter import Coordinator, git
from integration.pi.agent import PiAgent
from integration.pi.server import Bridge, shared_routes
from shared.tracer import Tracer


class SharedCheckout(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = directory / "repo"
        self.repo.mkdir()
        (self.repo / "app.py").write_bytes(b"TIMEOUT = 30\r\nPORT = 80\r\n")
        for args in (("init", "-b", "main"), ("config", "core.autocrlf", "false"),
                     ("add", "-A"), ("commit", "-m", "init")):
            self.assertEqual(git(self.repo, *args)[0], 0)
        self.coordinator = Coordinator(directory, {}, Tracer(directory / "trace.jsonl"), repo=self.repo)
        self.routes = shared_routes(self.coordinator)

    def call(self, actor, tool, **args):
        return self.routes["/tool"]({"actor": actor, "cwd": str(self.repo), "tool": tool, "args": args})

    def edit(self, actor, old, new, path="app.py"):
        return self.call(actor, "edit", path=path, edits=[{"oldText": old, "newText": new}])

    def commits(self):
        return int(git(self.repo, "rev-list", "--count", "HEAD")[1])

    def test_stale_edit_is_rejected_then_both_changes_commit(self):
        for actor in ("A", "B"):
            self.assertIn("TIMEOUT = 30", self.call(actor, "read", path="app.py")["text"])
        self.assertFalse(self.edit("A", "30", "60")["rejected"])
        stale = self.edit("B", "PORT = 80", "PORT = 8080")
        self.assertTrue(stale["rejected"])
        self.assertIn("WRITE REJECTED", stale["text"])
        self.call("B", "read", path="app.py")
        self.assertFalse(self.edit("B", "PORT = 80", "PORT = 8080")["rejected"])
        self.assertEqual((self.repo / "app.py").read_bytes(), b"TIMEOUT = 60\r\nPORT = 8080\r\n")
        self.assertEqual(self.commits(), 3)
        self.assertEqual(git(self.repo, "status", "--porcelain"), (0, ""))
        self.assertEqual(git(self.repo, "branch", "--format=%(refname:short)"), (0, "main"))

    def test_outside_change_rejects_the_edit_built_on_the_old_view(self):
        self.call("A", "read", path="app.py")
        (self.repo / "app.py").write_bytes(b"TIMEOUT = 30\r\nPORT = 443\r\n")
        self.assertIn("WRITE REJECTED", self.edit("A", "30", "60")["text"])
        self.assertIn(b"443", (self.repo / "app.py").read_bytes())

    def test_write_needs_a_read_of_an_existing_file_and_creates_new_ones(self):
        self.assertIn("before editing", self.call("A", "write", path="app.py", content="x\n")["text"])
        self.assertIn("Successfully wrote", self.call("A", "write", path="new.py", content="x\n")["text"])
        self.assertIn("before editing", self.call("B", "write", path="new.py", content="y\n")["text"])
        self.assertEqual(self.commits(), 2)

    def test_staged_changes_block_publication_and_paths_stay_inside(self):
        self.call("A", "read", path="app.py")
        (self.repo / "other.py").write_text("1\n")
        git(self.repo, "add", "other.py")
        self.assertTrue(self.edit("A", "30", "60")["rejected"])
        self.assertEqual(self.commits(), 1)
        for path in ("../outside.py", ".git/config"):
            with self.subTest(path=path):
                self.assertIn("Error", self.call("A", "read", path=path)["text"])

    def test_overlap_notice_arrives_with_the_next_result_and_close_drops_the_actor(self):
        self.call("A", "declare_intent", paths=["app.py"])
        self.assertIn("Overlap notice", self.call("B", "declare_intent", paths=["app.py"])["text"])
        first = self.call("A", "read", path="app.py")["text"]
        self.assertIn("both declared that they will edit app.py", first)
        self.assertNotIn("outside editor", first)
        self.routes["/close"]({"actor": "A"})
        self.assertEqual(list(self.coordinator.worktrees), ["B"])


class History(unittest.TestCase):
    def test_a_supplied_view_reaches_the_model_as_a_tool_call(self):
        seen = []
        agent = PiAgent(lambda messages, tools: seen.extend(messages) or {"content": "Done"}, [], {}, max_turns=2)
        agent.cwd, agent.run_turns = Path("/tmp/work"), 0
        agent.say("task")
        agent.observe({"path": "app.py"}, "contents")
        sequence = [*agent.pending, {"role": "user", "content": "go"}]
        agent.history["prompt"] = sequence
        agent._chat({"messages": [{"role": "user", "content": [{"type": "text", "text": "prompt"}]}]})
        self.assertEqual([m["role"] for m in seen], ["user", "assistant", "tool", "user"])
        self.assertEqual(seen[2]["tool_call_id"], seen[1]["tool_calls"][0]["id"])


@unittest.skipUnless(shutil.which("pi"), "pi is not installed")
class Extension(unittest.TestCase):
    def test_edits_sent_as_a_json_string_are_accepted(self):
        """Starts a real pi process with a scripted model."""
        edits = json.dumps([{"oldText": "a", "newText": "b"}])
        arguments = json.dumps({"path": "app.py", "edits": edits})
        call = {"id": "1", "type": "function", "function": {"name": "edit", "arguments": arguments}}
        replies = iter([{"content": "", "tool_calls": [call]}, {"content": "Done"}])
        received = []
        agent = PiAgent(lambda messages, tools: next(replies), [],
                        {"file_editor": lambda **args: received.append(args) or "ok"}, max_turns=3)
        self.addCleanup(agent.close)
        agent.run("task")
        self.assertEqual([args["edits"] for args in received], [json.loads(edits)])


class Token(unittest.TestCase):
    def test_requests_need_the_token(self):
        with Bridge({"/tool": lambda body: {"ok": body}}) as bridge:
            def post(token):
                request = urllib.request.Request(bridge.url + "/tool", data=json.dumps(1).encode(),
                                                 headers={"Authorization": f"Bearer {token}"})
                server = Thread(target=bridge.handle_request)
                server.start()
                try:
                    with urllib.request.urlopen(request, timeout=10) as response:
                        return json.load(response)
                finally:
                    server.join(10)

            self.assertEqual(post(bridge.token), {"ok": 1})
            with self.assertRaises(HTTPError) as refused:
                post("guess")
            self.assertEqual(refused.exception.code, 401)
            refused.exception.close()


if __name__ == "__main__":
    unittest.main()
