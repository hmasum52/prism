# Prism for coding agent concurrency

Prism stands for Parallel Repository Isolation and State Management. It combines four mechanisms that the baselines use separately. Each session works in its own git worktree, every write is validated against the file versions the session read, the affected sessions are told as soon as an overlap is visible, and a session whose write is rejected revises its own change with the shared recovery agent. A state store holds the file versions, the declared edit intent and an edit log. The design is described in `docs/progress/progress.typ` and `docs/diagram/architecture.svg`.

Prism runs the same scripted scenario replay as `baseline/`. CAID, STORM and Prism receive the same scheduled operations from the same 24 fixtures, and the engineer loop handles recovery. The TinyAgent integration runs those fixtures with model-generated edits. [Integration guide](../integration/README.md)

## Requirements

Same as `baseline/README.md`. Python 3.11 or newer, uv, the git command line tool, and a `.env` at the repo root holding `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `MODEL`. Prism adds no dependency.

## How to run

Run these from the repo root.

| Goal | Command |
|---|---|
| Install | `uv sync` |
| Run deterministic smoke checks | `uv run python prism/smoke.py` |
| Run the model smoke cases | `uv run python prism/run.py claude-code-104352 opencode-60509 pi-2327` |
| Run all 24 after verifying the smoke traces | `uv run python prism/run.py` |
| Use another cache folder | append `--cache-dir <folder>` to the run command |
| Call the model every time and skip the cache | append `--no-cache` |
| Call the model every time and overwrite the cache entries | append `--force` |
| Compare approaches | `uv run python prism/compare.py baseline/runs/qwen3-coder-30b prism/runs/qwen3-coder-30b` |
| View a trace in the terminal | `uv run python shared/view_trace.py --output-dir prism/runs/qwen3-coder-30b pi-2327` |
| View traces in Streamlit | `uv run streamlit run shared/viewer_app.py -- --output-dir prism/runs/qwen3-coder-30b` |

By default each scenario writes `results.json` and `trace.jsonl` under `prism/runs/<model>/<scenario>/`. Reruns replace both files for the selected scenarios. Use `--output-dir` with a fresh path for a single batch export. The original sweeps are preserved under `prism/runs/qwen3-coder-30b/history/`.

## Layout

| Path | Purpose |
|---|---|
| `engine.py` | The coordinator and the replay of one scenario, `run(scenario, llm)` |
| `state.py` | The state store with file versions, declared intent and the edit log |
| `run.py` | Runs the baseline runner with the Prism engine, so the output is the baseline layout |
| `compare.py` | Prints one table per scenario and a summary for CAID, STORM and Prism |
| `smoke.py` | Deterministic smoke checks with a scripted recovery agent |
| `cache/` | Model replies and token usage of Prism runs, same format as `baseline/cache` |
| `runs/` | Model folders with per-scenario outputs and the original batch exports under `history/` |
| `../shared/` | The file editor, the engineer loop, the tracer and both trace viewers used by all three approaches |

`run(scenario, llm)` returns the same keys as the CAID and STORM engines, namely the final files, the committed files, the step where a conflict was detected, the actors notified, the counters the oracles read, the operations and the repairs. The `integrations` list holds the edit log of the state store, one entry per new file version.

## How the four mechanisms map to the code

| Mechanism | Where |
|---|---|
| Worktree isolation per session | `engine.py` creates `git worktree add -b agent_<actor>` for every actor that is not an outside editor. The worktree holds the files the session viewed or wrote |
| Freshness validation | `validate` and `propose` in `engine.py` check every write with the two STORM rules. The target version must equal the expected version and no file in the read set may have moved |
| Overlap notification | `announce`, `notify` and the declare step in `engine.py` tell a session at the first step where the overlap is visible |
| Repair | `recover` in `engine.py` runs the shared `Agent` from `shared/tools.py`, and each edit it makes goes through `propose` again |
| State store | `state.py` holds `version`, `intent` and `log`, and a content digest for each file |

```
 scheduled steps, same fixtures and order as CAID and STORM
   |
   |   session A            session B          outside editor (user, editor, other)
   v   wt_A, agent_A        wt_B, agent_B        |
 +------------------+  +------------------+      |  writes the main checkout directly
 | view, write,     |  | view, write,     |      |
 | str_replace ...  |  | str_replace ...  |      |
 +--------+---------+  +---------+--------+      |
          |    propose(actor, path, content, expected version)
          v                      v               v
 +--------------------------------------------------------------------+
 | coordinator                                                        |
 |  state store  version[path]  intent[actor]  edit log  digest[path] |
 |                                                                    |
 |  validate  target version == expected  and  read set still fresh   |
 |     fresh  -> copy into the worktree and into main, commit,        |
 |               version + 1, announce to every open session that     |
 |               read an older version or declared the file           |
 |     stale  -> reject with diff and current file, notify the writer |
 |               recovery agent revises, the new write is validated   |
 |               again by the same path                               |
 |  sync after every step  digest of main moved -> new version,       |
 |               announce, so an outside edit is seen at its own step  |
 |  declare  another session declared the same path -> notify both    |
 +----------------------------------+---------------------------------+
                                    v
                    main repository, branch main (HEAD)
```

## Scripted scenario replay

Scheduled operations are submitted as written, as in the baselines. The model is called only for recovery.

| Step | Prism behavior |
|---|---|
| `read` | A view through the coordinator. The worktree copy is refreshed, the version joins the read set and the observation joins the actor conversation |
| `write` | Validated with the version named by `based_on`. A reference of 0 means the initial repo, a step number means the view or write of that step. Without a reference the actor last view is used, or what its worktree holds when it never viewed the file. A shell, apply patch or write tool is validated the same way because it reaches main only through the coordinator |
| `call` edit | A `str_replace` through the same tool. A rejection starts recovery |
| `call` search | Runs against the actor worktree |
| `declare` | Stores the intent. If another session declared the same path, both sessions are notified at that step |
| `external_edit` | Writes the main checkout. The coordinator sees the new digest at the end of the step and notifies every open session that read an older version |
| `commit`, `land`, `wait` | No counterpart. A validated write is already committed in main |
| `checkout` | Runs in the actor worktree only |
| `revert` | Restores the worktree from the snapshot of that step, then validates the restored files that differ from what the session saw, so only the session own files can reach main |

A session is closed after its last step and is not notified again. The recovery agent is invoked only when a write is rejected. It receives the notices queued earlier, the content it proposed, the diff and current file, and its task. It uses `file_editor` with the commands view, create, str_replace and insert, and it stops on a reply without a tool call or after 50 iterations.

## Tracing

Prism writes `trace.jsonl` through the shared tracer, with the baseline span types plus two of its own.

| Type | What it covers | Main attributes |
|---|---|---|
| WORKFLOW | The whole run, then one scenario under Prism | model, temperature, seed, pass or fail, detect step, notified actors, calls, tokens |
| TASK | A scheduled step or scoring | step number, actor, operation, path |
| OPERATION | A scheduled write or call | dispatch, completion and outcome |
| COORD | A validation decision, a rejection or an outside change found by the sync | expected and current version, accept or reject, stale files |
| INTEGRATE | A validated write copied into main and committed | actor, path, new version |
| NOTIFY | One overlap notification | recipient, step, reason which is stale read or declared intent, path |
| AGENT | One recovery agent run | actor, iterations used, how it ended |
| CHAT | One model call | model, prompt hash, cache hit, tokens, messages and reply |
| TOOL | One `file_editor` call | arguments, result text, whether it was rejected |

```
WORKFLOW  run
 '-- WORKFLOW  <scenario> / prism
      |-- TASK   t=2 B write config.py
      |    '-- OPERATION  scheduled write
      |         '-- COORD  write check
      |              '-- INTEGRATE  config.py v2 into main
      |                   '-- NOTIFY  notify A
      |-- TASK   t=3 A write config.py
      |    '-- OPERATION  scheduled write
      |         |-- COORD  write check and reject
      |         '-- AGENT  A write recovery
      |              |-- CHAT, TOOL  view and edit
      |              '-- COORD  write check
      |                   '-- INTEGRATE  config.py v3 into main
      '-- TASK   score oracles
```

## Comparison with CAID and STORM

Run the same scenarios under CAID and STORM and under Prism, then pass both run directories to `compare.py`.

```
uv run python baseline/run.py pi-2327
uv run python prism/run.py pi-2327
uv run python prism/compare.py baseline/runs/qwen3-coder-30b/pi-2327 prism/runs/qwen3-coder-30b/pi-2327
```

All three runners use the same fixture loader, `tasks.yaml`, cached model wrapper, scoring and run layout, and read the model, temperature and seed from `.env` and `baseline/run.py`. Prism uses the same cached model wrapper with its own cache folder, `prism/cache`, so `baseline/cache` is never written by Prism. `--cache-dir` picks another folder for either approach, `--no-cache` never reads or writes the cache and `--force` always calls the model and replaces the stored entry. The last two cannot be combined and both spend API budget on every call. Entries are keyed by a hash of model, messages, tools and parameters, and a repeated Prism run is served from `prism/cache`.

`compare.py` prints one table per scenario with the oracle result, the detect step, the actors notified, the LLM calls, the total tokens and the wall time. The summary covers only the scenarios that every approach ran and reports the pass count, the token total, the LLM calls and the wall time of each approach. Wall time is the scenario span of the trace, and a cached model reply costs no time, so compare wall time only between live runs.

## Mapping decisions

- Runner. `prism/run.py` hands the Prism engine to `main` in `baseline/run.py`, so the loader, the cache, the tracing, the scoring and the output files are the baseline code.
- Integration. A validated write is copied into the main working tree and committed on its own. No git merge is needed, because validation guarantees that the write builds on the current version.
- Versions. A file found at startup is version 1 and every validated write or outside change adds one. Keys are real paths after the symlink rewrite, as in CAID.
- Implicit view. STORM treats a write with no earlier view as a fresh read. Prism sessions work in a worktree that holds the base files at version 1, so that snapshot is the view and a later change to the file is a stale write. The stale dependency check covers only the files a session viewed or wrote.
- Outside edits. The coordinator compares the digest of every file in the main checkout after each step, like a file watcher. STORM cannot see these edits and CAID sees them only at merge time.
- Notification. A session is told when a validated write or an outside edit moves a file it read, when a write lands on a file it declared, and when another session declares the same path. The notice joins the actor conversation and the first one sets the detect step. A rejected writer is also notified.
- Conflicts. The counter increases once per rejected write, as in STORM. A notice alone is not counted as a conflict.
- Recovery. The shared agent revises the change only after a rejection, because a proposed change exists only then. A notice that arrived earlier is already in its conversation.
- Edit log. The `integrations` entries are the edit log with a sequence number, step, actor, path, version, digest and whether the version came from a write or from outside.

## Known gaps

- Prism does not detect the shared git index race of `claude-code-90943`, the checkout of `codex-38541` or the whole worktree revert of `opencode-54026`, because no file overlap is visible. Isolation still keeps the committed files correct in the last two.
- Prism does not suppress the duplicate dispatches of `cline-7166` and `gemini-cli-26643`.
- The recovery quality depends on the model. When it keeps only one side of a change the oracle fails and the failure is reported as it is.
- The first version has no cross tool adapters and no wait or lock on a declared file.
