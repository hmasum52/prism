# Prism agent integration

This package connects the Prism coordinator to the upstream TinyAgent runtime from `illustrated-agents` version 0.1.1. Each actor works in a temporary Git worktree. The coordinator tracks the file versions each actor has read, warns about overlaps, and validates writes before publishing them to the shared branch. TinyAgent can reread files and retry a rejected write.

The same coordinator also runs under the pi coding agent, both in the benchmark and in your own terminals. [pi guide](pi/README.md)

## Run the integration

Run these commands from the project root with Python 3.12 or newer, Git, and `uv`. The project lockfile pins the upstream runtime.

| Task | Command |
| --- | --- |
| Run the offline two-agent smoke test | `uv run python -m integration.tinyagent` |
| List the benchmark scenario IDs | `uv run python -m integration.tinyagent --list-scenarios` |
| Run a live stale-write scenario | `uv run python -m integration.tinyagent --live pi-2327` |
| Run a live early-warning scenario | `uv run python -m integration.tinyagent --live codex-36719` |
| Run the full suite and replace its saved results for the configured model | `uv run python -m integration.tinyagent --all` |
| Run the integration unit tests | `uv run python -m unittest integration.test_adapter integration.tinyagent.test_agent integration.tinyagent.test_scenarios` |

Live runs use `OPENAI_BASE_URL`, `OPENAI_API_KEY`, and `MODEL` from the project's `.env`. When you select a benchmark scenario, its YAML supplies the starting files, event order, and pass criteria. TinyAgent generates edits through the managed file editor using the assigned tasks. [Scenario fixtures](../data/test/) · [Actor tasks](../baseline/tasks.yaml) · [TinyAgent guide](tinyagent/README.md)

## Run results

Benchmark runs write `results.json` and `trace.jsonl` under `integration/tinyagent/runs/<model>/<scenario>/`. Run a scenario again to replace both files in its folder, or use `--all` to rerun every fixture for the configured model. The offline smoke test writes under `integration/tinyagent/cache/runs/`. [Saved smoke runs](tinyagent/README.md#saved-smoke-runs)

Open a scored benchmark run or the built-in smoke test in Streamlit by passing its directory. Pass a model folder to see all of its scenarios, or omit the option to browse TinyAgent, CAID, STORM, and Prism together.

```powershell
uv run streamlit run shared/viewer_app.py -- --output-dir integration/tinyagent/runs/qwen3-coder-30b/pi-2327
```

## Package layout

| Path | Role |
| --- | --- |
| [adapter.py](adapter.py) | Manages worktrees, overlap notices, write validation, and Git publication |
| [state.py](state.py) | Tracks file versions, edit intent, and publication history |
| [engine.py](engine.py) | Runs the fixture timeline with scripted operations or TinyAgent edits |
| [tinyagent/](tinyagent/) | Connects the upstream runtime to Prism tools and runs benchmark scenarios |
| [pi/](pi/) | Connects the pi coding agent to Prism through a pi extension |

The original scripted benchmark has its own runner under [prism/](../prism/).
