# Prism, CAID and STORM on concurrent coding agents

This project replays 24 scripted concurrency scenarios from `data/test/` under three coordination approaches. Prism is our coordinator. CAID and STORM are the baselines. TinyAgent runs Prism inside a real agent loop. Every run writes a `results.json` with the verdict and a `trace.jsonl` with one line per event.

## Setup

Run every command from the repository root. Install the dependencies with uv.

```powershell
uv sync
```

Create a `.env` file in the repository root with the model connection.

```
OPENAI_BASE_URL=https://your-endpoint/v1
OPENAI_API_KEY=your-key
MODEL=qwen3-coder:30b
```

The saved caches and results were made with `qwen3-coder:30b`. A different `MODEL` misses the cache, so every reply becomes a live model call.

## Cache and live runs

Prism replies are cached in `prism/cache/` and CAID and STORM replies in `baseline/cache/`. The two caches stay separate. A run can use them in one of three ways.

| Flag | Behavior | Cost |
| --- | --- | --- |
| `--cache-only` | Uses saved replies and fails the scenario on a missing reply | Free |
| none | Uses saved replies and calls the model on a miss, then saves the reply | Free when cached |
| `--no-cache` | Calls the model every time and saves nothing | Paid |

TinyAgent keeps its own reply cache in `integration/tinyagent/cache/replies/`. A live TinyAgent run always calls the model and saves its replies there, and `--cache-only` replays them.

## Demo in the viewer

Start the viewer and choose **Live demo** in the sidebar.

```powershell
uv run streamlit run shared/viewer_app.py
```

1. Pick a scenario. The default is `opencode-30765`, the stale overwrite of `app.py` from the slides.
2. Pick a mode. **Cache only** replays saved replies and never calls the model. **Live** calls the model for every reply.
3. Pick a method, Prism, CAID, STORM or TinyAgent. TinyAgent in Cache only mode replays the replies saved by its last live run.
4. Press **Run**.

While the run is going the page shows the workspace after each step and the timeline of events as they finish. When it ends the page shows the result, the verdict, the scoring criteria and the full event list. The **Workspace** slider moves from the initial files through every step to the final files, with a diff against the previous version. At the final version the page also shows the expected files from the scenario.

Each demo run is saved to `demo/runs/<model>/<scenario>/<method>/` and replaces the previous run of the same scenario and method. Reopening the page with the same choice shows that saved run. The folder is ignored by git.

Two scenarios that show Prism clearly are `opencode-30765` and `cline-5292`. Prism passes both and CAID and STORM fail both. CAID on `codex-36719` has no cached reply, so it fails in Cache only mode.

The **Overview** and **One test** pages show the saved benchmark runs from `baseline/runs/`, `prism/runs/` and `integration/tinyagent/runs/`.

## Demo from the terminal

Each command below writes its run to the folder given with `--output-dir`. The folder must not already hold a run.

### Prism

```powershell
uv run python prism/run.py opencode-30765 --cache-only --output-dir demo/runs/terminal/prism
```

### CAID

```powershell
uv run python baseline/run.py opencode-30765 --engine caid --cache-only --output-dir demo/runs/terminal/caid
```

### STORM

```powershell
uv run python baseline/run.py opencode-30765 --engine storm --cache-only --output-dir demo/runs/terminal/storm
```

Without `--engine`, `baseline/run.py` runs CAID and STORM together. Without a scenario ID, both runners replay all 24 scenarios. Replace `--cache-only` with `--no-cache` for a live run.

### TinyAgent

```powershell
uv run python -m integration.tinyagent --live opencode-30765 --output-dir demo/runs/terminal/tinyagent
```

Replace `--live` with `--cache-only` to replay the replies saved by the last live run. Run `uv run python -m integration.tinyagent --list-scenarios` to list the scenario IDs.

### Viewing terminal runs

Each runner prints PASS, FAIL or ERROR per scenario with the failed checks. To browse the traces, point the viewer at the folder and open **One test**.

```powershell
uv run streamlit run shared/viewer_app.py -- --output-dir demo/runs/terminal
```

Repeat `--output-dir` to compare several folders side by side in the Overview table.

## Benchmark runs

Without `--output-dir` the runners save one folder per scenario under the approach's runs folder, such as `prism/runs/qwen3-coder-30b/opencode-30765/`. These are the results used in the slides, so prefer `--output-dir` for demos.
