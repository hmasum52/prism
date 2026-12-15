"""Run the pi demo or a selected benchmark scenario through Prism, or serve interactive pi sessions."""
import argparse
import json
import sys
from pathlib import Path

from integration.pi.agent import PiAgent, runtime_version
from integration.pi.server import serve
from integration.tinyagent import __main__ as runner
from integration.tinyagent.scenarios import Host


def scripted_response(actor):
    """The TinyAgent demo replies, expressed with pi's read and edit tools."""
    generate = runner.scripted_response(actor)

    def translated(messages, tools):
        reply = generate(messages, tools)
        for call in reply.get("tool_calls", []):
            function = call["function"]
            if function["name"] == "file_editor":
                args = json.loads(function["arguments"])
                function["name"] = "read" if args["command"] == "view" else "edit"
                new = {"path": args["path"]}
                if function["name"] == "edit":
                    new["edits"] = [{"oldText": args["old_str"], "newText": args["new_str"]}]
                function["arguments"] = json.dumps(new)
        return reply

    return translated


def main():
    interactive = argparse.ArgumentParser(add_help=False)
    interactive.add_argument("--serve", type=Path, metavar="REPO", help="coordinate interactive pi sessions in this repository")
    interactive.add_argument("--port", type=int, default=0, help="port for --serve")
    args, _ = interactive.parse_known_args()
    if args.serve:
        return serve(args.serve, args.port)
    quiet = {"-h", "--help", "--list-scenarios"} & set(sys.argv)  # these need no pi install
    host = Host(PiAgent, "pi" if quiet else runtime_version(), "pi", "prism-pi", Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(description=__doc__, parents=[interactive])
    return runner.main(host, scripted_response, parser)


if __name__ == "__main__":
    sys.exit(main())
