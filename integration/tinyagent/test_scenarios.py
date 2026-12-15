import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from integration.tinyagent import __main__ as cli
from integration.tinyagent.scenarios import FIXTURES, run_scenario
from shared.run_files import model_folder, run_destination


def reply(call_id, path, command, **fields):
    return {"tool_calls": [{"id": call_id, "type": "function", "function": {
        "name": "file_editor", "arguments": json.dumps({"path": path, "command": command, **fields}),
    }}]}


class ScenarioTests(unittest.TestCase):
    def run_fixture(self, name, generate):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            row = run_scenario(FIXTURES / f"{name}.yaml", output, generate, "offline-test")
            self.assertEqual(row, json.loads((output / "results.json").read_text())["rows"][0])
            self.assertEqual(row["status"], "pass", row["failures"])
            return row

    def test_stale_write_is_rejected_and_retried_on_current_view(self):
        a = "/workspace/pi-2327_worktree_S1/app.py"
        b = "/workspace/pi-2327_worktree_S2/app.py"
        view = reply("view", b, "view")
        responses = iter([
            reply("a", a, "str_replace", old_str="TIMEOUT = 30", new_str="TIMEOUT = 60"),
            {"content": "Done"},
            view,
            reply("b", b, "str_replace", old_str="PORT = 8000", new_str="PORT = 8080"),
            reply("reread", b, "view"),
            reply("retry", b, "str_replace", old_str="PORT = 8000", new_str="PORT = 8080"),
            {"content": "Done"},
        ])

        def generate(messages, tools):
            response = next(responses)
            action = response.get("tool_calls", [{}])[0].get("id")
            if action == "b":
                self.assertIn("app.py (v1)", messages[-1]["content"])
            if action == "reread":
                self.assertIn("WRITE REJECTED", messages[-1]["content"])
            if action == "retry":
                self.assertIn("app.py (v2)", messages[-1]["content"])
            return response

        row = self.run_fixture("pi-2327", generate)
        self.assertEqual(row["head"]["app.py"], "TIMEOUT = 60\nPORT = 8080\n")
        self.assertEqual(row["conflicts"], 1)
        self.assertTrue(row["criteria"]["repair_completed"])

    def test_overlap_notice_switches_the_next_actors_edit_target(self):
        session = "/workspace/codex-36719_worktree_A/session.py"
        ui = "/workspace/codex-36719_worktree_B/ui.py"
        responses = iter([
            reply("api", session, "str_replace", old_str="'pending'", new_str="'reset'"),
            {"content": "Done"},
            reply("ui", ui, "str_replace", old_str="def show_reset():\n    return 'unavailable'",
                  new_str="from session import reset_session\n\ndef show_reset():\n    return reset_session()"),
            {"content": "Done"},
        ])

        def generate(messages, tools):
            response = next(responses)
            if response.get("tool_calls", [{}])[0].get("id") == "ui":
                self.assertTrue(any("narrowed your assignment" in m["content"] for m in messages))
            return response

        row = self.run_fixture("codex-36719", generate)
        self.assertEqual(row["detected"], 2)
        self.assertEqual(row["notified"], ["A", "B"])
        self.assertEqual([op["path"] for op in row["operations"]], ["session.py", "ui.py"])

    def test_single_scenario_replaces_only_its_model_and_scenario(self):
        scenario = "codex-36719"
        model = "qwen3-coder:30b"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = root / "runs"
            model_dir = runs / model_folder(model)
            self.assertEqual(model_dir.name, "qwen3-coder-30b")
            selected = model_dir / scenario
            sibling = model_dir / "pi-2327"
            other_model = runs / "other-model" / scenario
            for output in (selected, sibling, other_model):
                output.mkdir(parents=True)
                saved_model = "other-model" if output == other_model else model
                (output / "results.json").write_text(json.dumps({"run": {"model": saved_model}}))
                (output / "trace.jsonl").write_text("old trace")
            (selected / "notes.txt").write_text("keep")
            generate = Mock(return_value={"content": "Done"})
            with (
                patch.object(cli, "__file__", str(root / "__main__.py")),
                patch.object(cli, "load_env", return_value={"MODEL": model}),
                patch.object(cli, "live_response", return_value=generate),
                redirect_stdout(StringIO()), redirect_stderr(StringIO()),
                patch.object(sys, "argv", ["tinyagent", "--live", scenario]),
            ):
                self.assertEqual(cli.main(), 1)
            self.assertEqual(generate.call_count, 2)
            summary = json.loads((selected / "results.json").read_text())
            self.assertEqual(summary["run"]["model"], model)
            self.assertEqual(summary["rows"][0]["status"], "fail")
            workflow = json.loads((selected / "trace.jsonl").read_text().splitlines()[-1])
            self.assertEqual(workflow["attrs"]["network_calls"], 2)
            self.assertEqual((selected / "notes.txt").read_text(), "keep")
            for output in (sibling, other_model):
                self.assertEqual((output / "trace.jsonl").read_text(), "old trace")
            with (
                patch.object(cli, "__file__", str(root / "__main__.py")),
                patch.object(cli, "load_env", return_value={"MODEL": "qwen3-coder-30b"}),
                patch.object(cli, "live_response") as live_response,
                redirect_stderr(StringIO()) as error,
                patch.object(sys, "argv", ["tinyagent", "--live", scenario]),
            ):
                self.assertEqual(cli.main(), 1)
                self.assertIn("contains results for qwen3-coder:30b", error.getvalue())
                live_response.assert_not_called()

    def test_full_run_replaces_every_fixture_for_the_configured_model(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixtures = root / "fixtures"
            fixtures.mkdir()
            models = root / "runs"
            for name in ("first", "second"):
                (fixtures / f"{name}.yaml").touch()
                for model in ("selected", "other"):
                    output = models / model / name
                    output.mkdir(parents=True)
                    (output / "results.json").write_text(json.dumps({"run": {"model": model}}))
                    (output / "trace.jsonl").write_text("old trace")

            def run(path, output, generate, model):
                self.assertEqual(model, "selected")
                output.mkdir()
                (output / "results.json").write_text(json.dumps({"run": {"model": model}, "scenario": path.stem}))
                (output / "trace.jsonl").write_text(path.stem)
                passed = path.stem == "second"
                return {"status": "pass" if passed else "fail", "pass": passed, "failures": [], "llm_calls": 1}

            with (
                patch.object(cli, "FIXTURES", fixtures),
                patch.object(cli, "__file__", str(root / "__main__.py")),
                patch.object(cli, "load_env", return_value={"MODEL": "selected"}),
                patch.object(cli, "live_response"),
                patch.object(cli, "run_scenario", side_effect=run) as run_scenario,
                patch.object(sys, "argv", ["tinyagent", "--all"]),
                redirect_stdout(StringIO()), redirect_stderr(StringIO()),
            ):
                self.assertEqual(cli.main(), 1)
                self.assertEqual(run_scenario.call_count, 2)
            for name in ("first", "second"):
                selected = models / "selected" / name
                self.assertEqual(json.loads((selected / "results.json").read_text())["scenario"], name)
                self.assertEqual((selected / "trace.jsonl").read_text(), name)
                self.assertEqual((models / "other" / name / "trace.jsonl").read_text(), "old trace")

    def test_force_restores_the_previous_pair_if_publication_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "results.json").write_text("old results")
            (output / "trace.jsonl").write_text("old trace")
            replace = Path.replace

            def fail_trace(source, target):
                if source.name == "trace.jsonl":
                    raise PermissionError("Cannot replace trace")
                return replace(source, target)

            with patch.object(Path, "replace", fail_trace), self.assertRaises(PermissionError):
                with run_destination(output, force=True) as stage:
                    stage.mkdir()
                    (stage / "results.json").write_text("new results")
                    (stage / "trace.jsonl").write_text("new trace")

            self.assertEqual((output / "results.json").read_text(), "old results")
            self.assertEqual((output / "trace.jsonl").read_text(), "old trace")
            self.assertCountEqual([p.name for p in output.iterdir()], ["results.json", "trace.jsonl"])
