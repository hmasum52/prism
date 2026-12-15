# Prism and pi

This integration puts Prism under the [pi coding agent](https://pi.dev/). A small pi extension replaces `read`, `write` and `edit` with tools of the same names that go through the Prism coordinator, and adds `declare_intent`. Prism itself stays in Python and the extension reaches it over a local HTTP port protected by a random token.

![How pi connects to Prism](../../docs/diagram/integration/prism-pi.svg)

## Requirements

Install pi with `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`. It needs Node.js 22.19 or newer. The integration was built and tested with pi 1.7.0. Run the commands below from the project root with Python 3.12 or newer, Git and `uv`.

## Use it on your own repository

Start the server and point it at a Git repository that has at least one commit.

```powershell
uv run python -m integration.pi --serve C:\path\to\repo
```

The server prints two environment variables and the path of the extension. Set the variables in every terminal that should cooperate, then start pi inside the repository with `pi -e <path to prism.ts>`. Each terminal is one actor. Set `PRISM_ACTOR` if you want to choose its name.

Prism tracks which version of each file an actor has read. An edit built on an old version is rejected, and pi receives the difference and the current content. A rejected edit can be sent again if it still applies, while a rejected write needs a new read. An accepted write becomes one commit on the current branch, authored by `prism`, that touches only that file. Publication is refused while something else is staged. Your Git configuration and hooks stay as they are. Stop the server with Ctrl+C.

bash stays enabled. A file that bash changes does not pass through Prism, so it is not committed and other actors hear nothing at that moment. Prism notices the change the next time any actor reads or writes that file, and rejects edits that were built on the earlier content. Reading outside the repository is only possible through bash.

## Smoke test and benchmark

| Task | Command |
| --- | --- |
| Run the offline smoke test with two pi processes and no model | `uv run python -m integration.pi` |
| List the benchmark scenario IDs | `uv run python -m integration.pi --list-scenarios` |
| Run one scenario with the configured model | `uv run python -m integration.pi --live pi-2327` |
| Replay the replies of the last live run | `uv run python -m integration.pi --cache-only pi-2327` |
| Run every scenario and replace the saved results | `uv run python -m integration.pi --all` |
| Run the unit tests | `uv run python -m unittest integration.pi.test_pi` |

Live runs read `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `MODEL` from the project's `.env`. Each scheduled edit can make up to 12 model calls. Results are written to `integration/pi/runs/<model>/<scenario>/`, and the reply cache in `integration/pi/cache/` is kept apart from every other cache. The viewer in [shared/viewer_app.py](../../shared/viewer_app.py) lists these runs and offers `pi` as a method.

During a run each actor is its own `pi --mode rpc` process with a temporary configuration folder, so your pi settings, extensions and context files are not used. Model requests pass through the Python process, which sets temperature 0 and records every reply. pi keeps its own system prompt and tools, so these scores are not strictly like for like with the [TinyAgent runs](../tinyagent/README.md). The bash tool is left out here for the same reason TinyAgent has none.

## Files

| Path | Role |
| --- | --- |
| [prism.ts](prism.ts) | pi extension that forwards the file tools |
| [server.py](server.py) | Local bridge, model reply encoding and the interactive server |
| [agent.py](agent.py) | Drives one pi process for the smoke test and benchmark |
| [\_\_main\_\_.py](__main__.py) | Command line, sharing the runners of the TinyAgent integration |
| [../adapter.py](../adapter.py) | The Prism coordinator used by both integrations |
