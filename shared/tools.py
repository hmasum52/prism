"""File editor tool and engineer loop shared by CAID, STORM and Prism.
The tool follows the OpenHands file_editor that CAID and STORM give their engineers (commands view, create, str_replace and insert).
undo_edit and view_range are left out, STORM disables undo_edit and the scenario files are tiny. There is no terminal tool, git is driven by the replay."""
import json

MAX_ITER = 50  # CAID, STORM and Prism cap an engineer at 50 iterations (config subagent_max_iterations)

# Description and parameter text follow openhands-tools file_editor definition.py
TOOLS = [{"type": "function", "function": {
    "name": "file_editor",
    "description": (
        "Custom editing tool for viewing, creating and editing files in plain-text format\n"
        "* State is persistent across command calls and discussions with the user\n"
        "* If `path` is a text file, `view` displays the result of applying `cat -n`.\n"
        "* The `create` command cannot be used if the specified `path` already exists as a file\n"
        "* This tool can be used for creating and editing files in plain-text format.\n\n"
        "Before using this tool:\n1. Use the view tool to understand the file's contents and context\n\n"
        "When making edits:\n   - Ensure the edit results in idiomatic, correct code\n   - Do not leave the code in a broken state\n"
        "   - Always use absolute file paths (starting with /)\n\n"
        "CRITICAL REQUIREMENTS FOR USING THIS TOOL:\n\n"
        "1. EXACT MATCHING: The `old_str` parameter must match EXACTLY one or more consecutive lines from the file, including all whitespace and indentation. "
        "The tool will fail if `old_str` matches multiple locations or doesn't match exactly with the file content.\n\n"
        "2. UNIQUENESS: The `old_str` must uniquely identify a single instance in the file:\n"
        "   - Include sufficient context before and after the change point (3-5 lines recommended)\n"
        "   - If not unique, the replacement will not be performed\n\n"
        "3. REPLACEMENT: The `new_str` parameter should contain the edited lines that replace the `old_str`. Both strings must be different."),
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string", "enum": ["view", "create", "str_replace", "insert"],
                    "description": "The commands to run. Allowed options are: `view`, `create`, `str_replace`, `insert`."},
        "path": {"type": "string", "description": "Absolute path to file or directory."},
        "file_text": {"type": "string", "description": "Required parameter of `create` command, with the content of the file to be created."},
        "old_str": {"type": "string", "description": "Required parameter of `str_replace` command containing the string in `path` to replace."},
        "new_str": {"type": "string", "description": "Optional parameter of `str_replace` command containing the new string (if not given, no string will be added). Required parameter of `insert` command containing the string to insert."},
        "insert_line": {"type": "integer", "description": "Required parameter of `insert` command. The `new_str` will be inserted AFTER the line `insert_line` of `path`."}},
        "required": ["command", "path"]}}}]


def locate(base, alias, shown, root):
    """Map the absolute path a model gave to (relative text, Path) under base, or (None, None) when it points elsewhere.
    A path outside root loses its leading slash only when that names an existing file, like _normalize_path in STORM."""
    if shown == root or shown.startswith(root + "/"):
        rel, fallback = shown[len(root) + 1:], False
    else:
        rel, fallback = shown.lstrip("/"), True
    f = (base / alias(rel)).resolve()
    if not f.is_relative_to(base.resolve()) or (fallback and not f.is_file()):
        return None, None
    return rel, f


def listing(shown, d):
    """What view prints for a directory, two levels deep without hidden items."""
    rows = [p for p in sorted(d.rglob("*")) if len(p.relative_to(d).parts) <= 2 and not any(x.startswith(".") for x in p.relative_to(d).parts)]
    return f"Here's the files and directories up to 2 levels deep in {shown}, excluding hidden items:\n" + "\n".join(f"{shown.rstrip('/')}/{p.relative_to(d).as_posix()}" for p in rows)


def cat_n(path, content):
    body = "".join(f"{i:6}\t{line}\n" for i, line in enumerate(content.splitlines(), 1))
    return f"Here's the result of running `cat -n` on {path}:\n{body}"


def edit_content(args, old):
    """Apply str_replace or insert to old. Returns (new content, None) or (None, error text). Messages follow the OpenHands editor."""
    path, cmd = args["path"], args["command"]
    if not all(isinstance(args.get(k), (str, type(None))) for k in ("old_str", "new_str", "file_text")):
        return None, "Error, `old_str`, `new_str` and `file_text` must be strings."
    if cmd == "str_replace":
        s, n = args.get("old_str"), args.get("new_str") or ""
        if not s:
            return None, "Parameter `old_str` is required for command str_replace."
        k = old.count(s)
        if k == 0:
            return None, f"No replacement was performed, old_str `{s}` did not appear verbatim in {path}."
        if k > 1:
            return None, f"No replacement was performed. Multiple occurrences of old_str `{s}`. Please ensure it is unique."
        return old.replace(s, n), None
    line, n = args.get("insert_line"), args.get("new_str")
    lines = old.splitlines(True)
    if n is None or not isinstance(line, int):
        return None, "Parameters `insert_line` and `new_str` are required for command insert."
    if not 0 <= line <= len(lines):
        return None, f"Invalid `insert_line` parameter {line}. It should be within the range of lines of the file 0 to {len(lines)}."
    head = "".join(lines[:line])
    if head and not head.endswith("\n"):
        head += "\n"
    return head + (n if n.endswith("\n") else n + "\n") + "".join(lines[line:]), None


class Agent:
    """One engineer conversation with its message list and its iteration budget."""

    def __init__(self, name, prompt, system=None):
        self.name = name  # the actor id, used to label the trace
        self.msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        self.used, self.n = 0, 0

    def say(self, text):
        self.msgs.append({"role": "user", "content": text})

    def observe(self, args, out):
        """Record a tool call the replay made for this engineer, such as a scripted read."""
        self.n += 1
        call = {"id": f"call_scripted_{self.n}", "type": "function", "function": {"name": "file_editor", "arguments": json.dumps(args)}}
        self.msgs += [{"role": "assistant", "content": "", "tool_calls": [call]}, {"role": "tool", "tool_call_id": call["id"], "content": out}]

    def run(self, llm, execute, why):
        """Let the model work until it answers without a tool call or the budget is gone. execute(name, args) returns the observation text."""
        with llm.tracer.span("AGENT", f"{self.name} {why}", actor=self.name, iterations_before=self.used) as at:
            at["ended"] = "interrupted"
            while self.used < MAX_ITER:
                m = llm.chat(self.msgs, TOOLS, phase="repair")
                self.used += 1
                self.msgs.append(m)
                if not m.get("tool_calls"):
                    at["ended"] = "text reply"
                    break
                for c in m["tool_calls"]:
                    try:
                        args = json.loads(c["function"]["arguments"] or "{}")
                    except ValueError:
                        args = None
                    ok = isinstance(args, dict) and isinstance(args.get("path"), str) and isinstance(args.get("command"), str)
                    out = execute(c["function"]["name"], args) if ok else "Error, the tool call needs valid JSON arguments with `command` and `path`."
                    self.msgs.append({"role": "tool", "tool_call_id": c["id"], "content": out})
            else:
                at["ended"] = "budget"
            at["iterations_used"] = self.used
