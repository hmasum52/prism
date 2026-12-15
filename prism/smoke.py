"""Deterministic smoke checks for Prism. No model is called, a scripted recovery agent stands in. Run with uv run python prism/smoke.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "baseline")]  # baseline first, so the name run below is baseline/run.py and not prism/run.py

import yaml
import run as baseline
import prism.engine as prism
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


def edit(sc, actor, path, old, new):
    return {"command": "str_replace", "path": f"/workspace/{sc['id']}_worktree_{actor}/{path}", "old_str": old, "new_str": new}


class Smoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = yaml.safe_load((baseline.HERE / "tasks.yaml").read_text(encoding="utf-8"))

    def scenario(self, name):
        return baseline.load(baseline.ROOT / "data" / "test" / f"{name}.yaml", self.tasks)

    def replay(self, sc, *actions):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            result = prism.run(sc, Replies(trace, actions))
            spans = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        return result, spans

    def test_notice_comes_before_the_stale_write_and_repair_is_validated(self):
        sc = self.scenario("claude-code-104352")
        res, _ = self.replay(sc)
        self.assertEqual((res["detected"], res["notified"]), (2, ["A"]))  # step 2 is B's write, A is told before its own write at step 3
        self.assertEqual(res["files"]["config.py"], "DEBUG=1\nPORT=80\n")  # the stale write never reached main
        self.assertFalse(res["repairs"][0]["resolved"])
        res, spans = self.replay(sc, edit(sc, "A", "config.py", "PORT=80", "PORT=8080"))
        self.assertEqual(score_of(sc, res), [])
        self.assertEqual(res["notified"], ["A"])  # B is closed after step 2 so the repaired write does not notify it
        self.assertEqual([s["attrs"]["decision"] for s in spans if s["type"] == "COORD" and "decision" in s["attrs"]], ["accept", "reject", "accept"])
        self.assertEqual([(e["actor"], e["t"], e["kind"]) for e in res["integrations"]], [("B", 2, "write"), ("A", 3, "write")])
        self.assertEqual(res["files"], res["head"])

    def test_one_worktree_per_editing_actor(self):
        calls, real = [], prism.git
        with mock.patch.object(prism, "git", lambda cwd, *a: (calls.append(a), real(cwd, *a))[1]):
            self.replay(self.scenario("claude-code-104352"))
        self.assertEqual(sum(a[:2] == ("worktree", "add") for a in calls), 2)

    def test_codex_36719_scope_revision_preserves_both_tasks(self):
        sc = self.scenario("codex-36719")
        for approach, engine in (*baseline.ENGINES, ("prism", prism)):
            with self.subTest(approach=approach), tempfile.TemporaryDirectory() as tmp:
                trace = Path(tmp) / "trace.jsonl"
                res = engine.run(sc, Replies(trace, []))
                spans = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
                criteria, failures = baseline.score(sc, res)
                notices = [(s["attrs"]["actor"], s["attrs"]["t"]) for s in spans if s["type"] == "NOTIFY"]
                scope_step = next(s["attrs"] for s in spans if s["type"] == "TASK" and s["attrs"]["t"] == 3)
                self.assertTrue(criteria["operation_attempted"])
                if approach == "prism":
                    self.assertEqual(failures, [])
                    self.assertEqual(sorted(notices), [("A", 2), ("B", 2)])
                    self.assertEqual(scope_step["op"], "declare")
                    self.assertEqual(res["operations"][-1]["path"], "ui.py")
                    self.assertEqual(res["repairs"], [])
                else:
                    self.assertFalse(criteria["detection"])
                    self.assertFalse(criteria["preservation"])
                    self.assertEqual(scope_step["op"], "wait")
                    self.assertEqual(res["operations"][-1]["path"], "session.py")

    def test_outside_edit_is_seen_at_its_own_step(self):
        sc = self.scenario("claude-code-94794")
        res, _ = self.replay(sc, edit(sc, "agent", "app.py", "x=2", "x=2\ny=3"))
        self.assertEqual((res["detected"], res["notified"]), (2, ["agent"]))
        self.assertEqual(score_of(sc, res), [])

    def test_revert_and_shell_writes_are_validated(self):
        sc = self.scenario("opencode-54026")
        res, _ = self.replay(sc)
        self.assertEqual((res["files"]["a.py"], res["files"]["b.py"], res["files"]["test_b.py"]), ("a1\n", "b1\n", "assert True\n"))
        self.assertEqual(res["integrations"][-1]["t"], 5)  # the revert reached main as a validated write of a.py only
        sc = self.scenario("opencode-31248")
        res, _ = self.replay(sc)
        self.assertEqual(res["operations"][-1]["result"], "rejected")
        self.assertEqual(res["files"]["s.txt"], "s0\nX\n")
        self.assertEqual(res["detected"], 5)

    def test_duplicate_dispatch(self):
        res, _ = self.replay(self.scenario("gemini-cli-26643"))
        self.assertEqual((res["duplicates"], len(res["operations"])), (2, 4))
        self.assertIn("No replacement", res["operations"][-1]["result"])


def score_of(sc, res):
    return baseline.score(sc, res)[1]


if __name__ == "__main__":
    unittest.main(verbosity=2)
