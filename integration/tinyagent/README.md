# Prism and TinyAgent runs

Run commands from the repository root with Python 3.12 or newer. The integration uses TinyAgent from the pinned `illustrated-agents` package. Use a scenario ID from `data/test/` to test it with the model configured in the project's `.env`.

```powershell
uv run python -m integration.tinyagent --list-scenarios
uv run python -m integration.tinyagent --live pi-2327
uv run python -m integration.tinyagent --live codex-36719
uv run python -m integration.tinyagent --all
```

`pi-2327` exercises a stale same-file update. `codex-36719` exercises an early overlap warning that redirects an actor to a different file. The YAML controls event order, starting file versions, and conditions for passing. TinyAgent generates edits and retries against Prism using the actor tasks in `baseline/tasks.yaml`. The runner evaluates the selected fixture with the existing benchmark scorer. Each scheduled edit can make up to 12 model calls with a 30-second timeout per call.

Each scenario has its own `results.json` and `trace.jsonl` under `integration/tinyagent/runs/<model>/<scenario>/`. The folder uses a Windows-safe form of the model name, such as `qwen3-coder-30b`. The results record the original model ID. Both shared viewers can open a scenario directory, a model directory, or the built-in smoke test.

```powershell
uv run streamlit run shared/viewer_app.py -- --output-dir integration/tinyagent/runs/qwen3-coder-30b/pi-2327
```

## Rerun behavior

Running one scenario replaces both saved files for that model and scenario. `--all` runs every fixture and replaces each scenario's files as its run finishes. `--force <scenario>` also runs the selected scenario live and replaces its saved files.

Use `--output-dir` to set a specific destination for a single scenario. For `--all`, it sets the parent directory that contains all scenario folders.

## Built-in smoke test

The upstream TinyAgent runtime runs two independent conversations in one process. The default mode uses scripted model replies, so it runs the coordinator without making model requests. [Prism adapter](agent.py)

```powershell
uv run python -m integration.tinyagent
```

Both actors declare an edit to `config.py` and read the same initial version from their own worktrees. Prism publishes A's first edit, rejects B's stale proposal, and accepts B's retry after B rereads the file. The demo verifies both changes in Git. [Shared coordinator](../adapter.py)

Scripted smoke test artifacts go under `integration/tinyagent/cache/runs/`. The demo repository is temporary. Append `--live` with no scenario ID to run the built-in smoke test against the configured model. With no scenario ID, `--force` replaces the latest live built-in smoke test. Each agent can make up to 12 model calls with a 30-second timeout per call.

## Saved smoke runs

| Run | Result | Files |
| --- | --- | --- |
| Built-in live smoke | Both edits were committed | [Summary](runs/live-smoke/results.json) · [Trace](runs/live-smoke/trace.jsonl) |
| `pi-2327` | The retry preserved both edits after a stale-write rejection | [Summary](runs/qwen3-coder-30b/pi-2327/results.json) · [Trace](runs/qwen3-coder-30b/pi-2327/trace.jsonl) |
| `codex-36719` | The overlap was detected on time, but the final files differed from the fixture | [Summary](runs/qwen3-coder-30b/codex-36719/results.json) · [Trace](runs/qwen3-coder-30b/codex-36719/trace.jsonl) |

The upstream integration records `agent_runtime` in its results. This field is absent in runs from the previous local runtime.
