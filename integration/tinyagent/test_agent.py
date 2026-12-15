"""Offline checks for TinyAgent message handling and tool dispatch."""
import unittest

from illustrated_agents import TinyAgent

from integration.tinyagent.agent import AgentError, PrismAgent


SCHEMAS = [{"type": "function", "function": {"name": "view", "parameters": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
}}}]


def call(arguments='{"path":"config.py"}', name="view"):
    return {"id": "view-1", "type": "function", "function": {"name": name, "arguments": arguments}}


class AgentTests(unittest.TestCase):
    def test_tool_results_use_the_native_call_id_and_notices_follow_the_result(self):
        replies = iter([{"tool_calls": [call()]}, {"content": "Finished"}])
        notices = iter([[], ["The file version moved."]])
        requests = []

        def respond(messages, schemas):
            self.assertEqual(schemas, SCHEMAS)
            requests.append(list(messages))
            return next(replies)

        agent = PrismAgent(respond, SCHEMAS, {"view": lambda path: path}, max_turns=2,
                           notices=lambda: next(notices))
        self.assertIs(type(agent.runtime), TinyAgent)
        self.assertEqual(agent.run("View the file."), "Finished")
        assistant, result, notice = requests[1][-3:]
        self.assertEqual(assistant["tool_calls"], [call()])
        self.assertEqual(result, {"role": "tool", "tool_call_id": "view-1", "content": "config.py"})
        self.assertEqual(notice, {"role": "user", "content": "The file version moved."})

    def test_invalid_tool_calls_return_observations_without_running_handlers(self):
        attempts = [call("bad JSON"), call("[]"), call("{}"),
                    call('{"path":"config.py","extra":true}'), call(name="unregistered")]
        replies = iter([{"tool_calls": [attempt]} for attempt in attempts] + [{"content": "Stopped"}])
        agent = PrismAgent(lambda messages, tools: next(replies), SCHEMAS,
                           {"view": lambda path: self.fail("Invalid tool call was dispatched")}, max_turns=6)
        self.assertEqual(agent.run("View the file."), "Stopped")
        results = [m["content"] for m in agent.memory.get_messages() if m["role"] == "tool"]
        self.assertCountEqual(results, [
            "Supply a JSON object with the tool arguments.", "Supply a JSON object with the tool arguments.",
            "Supply all required arguments for view.", "Use only the declared arguments for view.",
            "The requested tool is unavailable. Use a registered tool.",
        ])

    def test_reaching_the_turn_budget_ends_the_run(self):
        actions = []
        agent = PrismAgent(lambda messages, tools: {"tool_calls": [call()]}, SCHEMAS,
                           {"view": lambda path: actions.append(path) or path}, max_turns=2)
        with self.assertRaisesRegex(AgentError, "turn budget"):
            agent.run("View the file.")
        self.assertEqual(agent.turns, 2)
        self.assertEqual(actions, ["config.py", "config.py"])

    def test_multiple_calls_in_one_reply_are_rejected_before_dispatch(self):
        agent = PrismAgent(lambda messages, tools: {"tool_calls": [call(), call()]}, SCHEMAS,
                           {"view": lambda path: self.fail("Unexpected tool execution")}, max_turns=2)
        with self.assertRaisesRegex(AgentError, "one tool call per turn"):
            agent.run("View the file.")


if __name__ == "__main__":
    unittest.main()
