"""Connect the upstream TinyAgent runtime to Prism and its managed tools."""
import json
from functools import partial
from importlib.metadata import version

from illustrated_agents import Memory, NativeReAct, NativeTools, Response, TinyAgent


RUNTIME = f"illustrated-agents {version('illustrated-agents')}"


class AgentError(RuntimeError):
    pass


class ToolMemory(Memory):
    def add(self, role, content, tool_call=None, **kwargs):
        super().add(role, content, tool_call=tool_call, **kwargs)
        if role == "tool":
            self.messages[-1]["tool_call_id"] = self.messages[-2]["tool_calls"][0]["id"]


class ManagedTools(NativeTools):
    def __init__(self, schemas, handlers):
        super().__init__()
        self._schemas = schemas
        self.handlers = handlers
        self.parameters = {}
        for schema in schemas:
            function = schema["function"]
            name = function["name"]
            self.parameters[name] = function["parameters"]
            self.add_tool(name, partial(self._dispatch, name))

    @property
    def schemas(self):
        return self._schemas

    def parse(self, response):
        try:
            return super().parse(response)
        except (TypeError, ValueError):
            name = response.tool_call["function"]["name"]
            return Response(content=response.content, tool_call={"tool": name, "kwargs": None})

    def execute(self, response):
        name = response.tool_call["tool"]
        if not isinstance(name, str) or name not in self.registry or name not in self.handlers:
            return "The requested tool is unavailable. Use a registered tool."
        arguments = response.tool_call["kwargs"]
        if not isinstance(arguments, dict):
            return "Supply a JSON object with the tool arguments."
        parameters = self.parameters[name]
        if any(key not in arguments for key in parameters.get("required", [])):
            return f"Supply all required arguments for {name}."
        if arguments.keys() - parameters["properties"].keys():
            return f"Use only the declared arguments for {name}."
        return super().execute(response)

    def _dispatch(self, name, **arguments):
        return self.handlers[name](**arguments)


class PrismAgent:
    def __init__(self, respond, schemas, handlers, *, max_turns, notices=None):
        self.respond = respond
        self.turns = 0
        self.finished = False
        self.memory = ToolMemory()
        self.tools = ManagedTools(schemas, handlers)
        self.notices = notices
        self.observations = 0
        self.runtime = TinyAgent(self, self.memory, self.tools, NativeReAct(max_steps=max_turns), self._display)

    def generate(self, messages, tools):
        self.turns += 1
        reply = self.respond(messages, tools)
        content = reply.get("content") or ""
        calls = reply.get("tool_calls") or []
        if not calls:
            self.finished = True
            return Response(content=content)
        if len(calls) != 1:
            raise AgentError("TinyAgent accepts one tool call per turn")
        call = calls[0]
        if not isinstance(call, dict) or not call.get("id") or call.get("type") != "function":
            raise AgentError("The model must return a native function call with an ID")
        function = call.get("function")
        if not isinstance(function, dict) or "name" not in function:
            raise AgentError("The model must supply a function for the tool call")
        if "arguments" not in function:
            call = {**call, "function": {**function, "arguments": ""}}
        return Response(content=content, tool_call=call)

    def say(self, text):
        self.memory.add("user", text)

    def observe(self, args, output):
        self.observations += 1
        call = {"id": f"fixture-{self.observations}", "type": "function",
                "function": {"name": "file_editor", "arguments": json.dumps(args)}}
        self.memory.add("assistant", "", tool_call=call)
        self.memory.add("tool", output)

    def _display(self, event, data=None):
        if event == "thinking" and self.notices is not None:
            for notice in self.notices():
                self.say(notice)

    def run(self, task):
        self.finished = False
        answer = self.runtime.run(task)
        if not self.finished:
            raise AgentError("TinyAgent exhausted its model turn budget")
        return answer
