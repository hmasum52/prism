"""Deterministic smoke checks for replay, recovery, and scoring. Run before model inference."""
import json
import tempfile
import types
import unittest
from pathlib import Path

import yaml
from run import HERE, LLM, ROOT, caid, load, score, storm
from shared.tracer import Tracer


class Replies:
    def __init__(self, path, actions):
        self.tracer = Tracer(path)
        self.actions = iter(actions)

    def chat(self, messages, tools, phase):
        if phase != "repair":
            raise AssertionError("scripted replay called the model outside recovery")
        action = next(self.actions, None)
        if action is None:
            return {"role": "assistant", "content": "Finished"}
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "repair", "type": "function", "function": {"name": "file_editor", "arguments": json.dumps(action)}}]}


class Smoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))

    def scenario(self, name):
        return load(ROOT / "data" / "test" / f"{name}.yaml", self.tasks)

    def replay(self, engine, sc, *actions):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            result = engine.run(sc, Replies(trace, actions))
            spans = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        return result, spans

    def test_external_stale_attempt(self):
        sc = self.scenario("codex-55884")
        for engine in (caid, storm):
            res, _ = self.replay(engine, sc)
            event, = res["operations"]
            self.assertEqual((event["t"], event["dispatched"], event["completed"]), (3, True, True))
            self.assertIsNone(res["detected"])
            if engine is storm:
                self.assertEqual(event["result"], "accepted")
                self.assertEqual(res["files"]["View.swift"], "let v = 1\n")
            else:
                self.assertEqual(res["integrations"][0]["outcome"], "nothing to merge")
                self.assertEqual(res["files"]["View.swift"], "let v = 2\n")

    def test_partial_and_complete_repair(self):
        sc = self.scenario("opencode-60509")
        edit = {"command": "str_replace", "path": "/workspace/opencode-60509/c.ts", "old_str": "W", "new_str": "W-edited"}
        for actions in ([], [edit]):
            res, _ = self.replay(storm, sc, *actions)
            criteria, failures = score(sc, res)
            self.assertTrue(criteria["detection"])
            self.assertEqual(criteria["preservation"], bool(actions))
            self.assertEqual(bool(failures), not actions)

    def test_merge_repair(self):
        sc = self.scenario("pi-2327")
        edit = {"command": "str_replace", "path": "/workspace/pi-2327_worktree_S2/app.py",
                "old_str": "<<<<<<< HEAD\nTIMEOUT = 30\nPORT = 8080\n=======\nTIMEOUT = 60\nPORT = 8000\n>>>>>>> main",
                "new_str": "TIMEOUT = 60\nPORT = 8080"}
        for actions in ([], [edit]):
            res, _ = self.replay(caid, sc, *actions)
            self.assertEqual(res["repairs"][0]["resolved"], bool(actions))
            self.assertEqual(res["head"]["app.py"], "TIMEOUT = 60\nPORT = 8080\n" if actions else "TIMEOUT = 60\nPORT = 8000\n")
            self.assertEqual(res["files"], res["head"])

    def test_stale_dependency(self):
        sc = self.scenario("claude-code-104352")
        sc["repo"]["files"]["target.py"] = "old\n"
        sc["steps"][-1].update(path="target.py", real="target.py", content="new\n")
        del sc["steps"][-1]["based_on"]
        res, spans = self.replay(storm, sc)
        rejection, = [s["attrs"] for s in spans if s["attrs"].get("decision") == "reject"]
        self.assertEqual(rejection["stale_files"], ["config.py"])
        self.assertFalse(rejection["target_conflict"])
        self.assertEqual(res["files"]["target.py"], "old\n")

    def test_register_discovered_path(self):
        sc = self.scenario("codex-55884")
        sc["steps"].insert(0, {"actor": "editor", "op": "external_edit", "t": 0,
                               "path": "new.txt", "real": "new.txt", "content": "external\n"})
        sc["steps"][1].update(path="new.txt", real="new.txt")
        sc["steps"][-1].update(path="new.txt", real="new.txt")
        res, spans = self.replay(storm, sc)
        self.assertEqual(res["operations"][0]["expected_version"], 1)
        self.assertTrue(any("(v1," in s["attrs"].get("result", "") for s in spans))

    def test_expected_outcomes(self):
        for name in ("pi-9389", "claude-code-43138"):
            sc = self.scenario(name)
            path, original = next(iter(sc["expected"]["final_files"].items()))
            reverse, = sc["expected"]["alternate_final_files"][path]
            res = {"files": {}, "head": {}, "detected": 4, "notified": [],
                   "operations": [{"t": s["t"], "dispatched": True} for s in sc["steps"] if s["op"] == "write"],
                   "repairs": []}
            for content, ok in [(original, True), (reverse, True), (original.removesuffix("\n"), True), (original.splitlines(True)[0], False),
                                (original + original.splitlines(True)[-1], False)]:
                res["files"][path] = content
                self.assertEqual(score(sc, res)[0]["preservation"], ok)
        sc = self.scenario("claude-code-104352")
        res, _ = self.replay(storm, sc)
        res.update(detected=4, notified=[])
        criteria, _ = score(sc, res)
        self.assertFalse(criteria["detection"])
        self.assertFalse(criteria["notification"])

    def test_duplicate_dispatch(self):
        sc = self.scenario("gemini-cli-26643")
        for engine in (caid, storm):
            res, _ = self.replay(engine, sc)
            self.assertEqual(res["duplicates"], 2)
            self.assertEqual(len(res["operations"]), 4)
            self.assertTrue(all(e["completed"] for e in res["operations"]))
            self.assertEqual(res["operations"][0]["matches"], [])
            self.assertIn("No replacement", res["operations"][-1]["result"])

    def test_stash_conflict_is_observable_without_notification(self):
        res, _ = self.replay(caid, self.scenario("codex-5807"))
        integration, = res["integrations"]
        self.assertEqual(integration["outcome"], "stash restoration conflict")
        self.assertEqual(integration["attempts"][0]["stash_conflict_files"], ["main.c"])
        self.assertFalse(integration["attempts"][0]["actor_notified"])
        self.assertEqual(res["notified"], [])

    def test_shell_bypasses_coordinator(self):
        res, spans = self.replay(storm, self.scenario("opencode-31248"))
        self.assertEqual(res["operations"][-1]["result"], "unmediated shell write")
        self.assertFalse(any(s["type"] == "COORD" and s["attrs"].get("path") == "s.txt" for s in spans))


class CacheModes(unittest.TestCase):
    """The cache modes of the shared model wrapper, checked with a fake client that counts its calls."""

    def llm(self, tmp, cache, mode, n=[0]):
        def create(**kw):
            n[0] += 1
            msg = types.SimpleNamespace(content=f"reply {n[0]}", tool_calls=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=1))
        llm = LLM({"MODEL": "fake", "OPENAI_BASE_URL": "x", "OPENAI_API_KEY": "x"}, Path(tmp), cache, mode)
        llm.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        return llm

    def test_use_off_and_force(self):
        ask = lambda llm: llm.chat([{"role": "user", "content": "probe"}], [], "repair")["content"]
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            first = self.llm(tmp, cache, "use")
            reply = ask(first)
            self.assertEqual((ask(first), first.network, len(list(cache.glob("*.json")))), (reply, 1, 1))  # the second call is a hit
            again = self.llm(tmp, cache, "use")
            self.assertEqual((ask(again), again.network), (reply, 0))  # a new run reads the stored reply
            off = self.llm(tmp, cache, "off")
            self.assertNotEqual(ask(off), reply)  # off ignores the stored reply
            self.assertEqual(json.loads(next(cache.glob("*.json")).read_text(encoding="utf-8"))["message"]["content"], reply)  # and leaves it alone
            forced = self.llm(tmp, cache, "force")
            new = ask(forced)
            self.assertEqual((forced.network, len(list(cache.glob("*.json")))), (1, 1))
            self.assertEqual(json.loads(next(cache.glob("*.json")).read_text(encoding="utf-8"))["message"]["content"], new)  # force overwrote the entry
            fresh = Path(tmp) / "never"
            self.assertEqual((ask(self.llm(tmp, fresh, "off")) is not None, fresh.exists()), (True, False))  # off writes nothing, not even the folder


if __name__ == "__main__":
    unittest.main(verbosity=2)
