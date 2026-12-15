# Baselines for coding agent concurrency

The benchmark uses **scripted scenario replay**. Both baselines receive the same scheduled operations, and an LLM participates in conflict recovery. The replay compares CAID’s worktree isolation and branch-and-merge integration with STORM’s write-time conflict control. [CAID workspace isolation and integration](https://arxiv.org/html/2603.21489v1#S2.SS3) · [STORM write-time conflict control](https://arxiv.org/html/2605.20563v1#S2.SS2)

## Requirements

- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/)
- The git command line tool, used for real worktrees and commits
- PyYAML, openai and streamlit (only for the trace viewer), installed by `uv sync` from the root `pyproject.toml`
- An OpenAI compatible endpoint with tool calling and a `.env` at the repo root holding `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `MODEL`

## How to run

Run these from the repo root.

| Goal | Command |
|---|---|
| Install | `uv sync` |
| Validate the 24 fixtures | `uv run python scripts/validate_scenarios.py` |
| Run deterministic smoke checks | `uv run python baseline/smoke.py` |
| Run the model smoke cases | `uv run python baseline/run.py claude-code-104352 opencode-60509 pi-2327` |
| Run all 24 after verifying the smoke traces | `uv run python baseline/run.py` |
| Use another cache folder | append `--cache-dir <folder>` |
| Call the model every time and skip the cache | append `--no-cache` |
| Call the model every time and overwrite the cache entries | append `--force` |

The cache is read and written in `baseline/cache` unless `--cache-dir` names another folder. `--no-cache` never reads or writes the cache, and `--force` always calls the model and replaces the stored entry, only after the live reply arrives. The two cannot be combined. They spend API budget on every call. Prism accepts the same options.

By default each scenario writes `results.json` and `trace.jsonl` under `baseline/runs/<model>/<scenario>/`. The CAID and STORM rows share the same scenario folder. Reruns replace both files for the selected scenarios. Use `--output-dir` with a fresh path when you want a single batch export. The original sweeps are preserved under `baseline/runs/qwen3-coder-30b/history/`.

## Layout

| Path | Purpose |
|---|---|
| `run.py` | Runner, scenario loader and cached LLM wrapper |
| `tasks.yaml` | One plain task sentence per write or edit step |
| `caid/engine.py` | CAID baseline on git worktrees, with the CAID prompts |
| `storm/engine.py` | STORM baseline on one shared workspace, with the STORM prompts |
| `cache/` | LLM replies and token usage, keyed by a hash of model, messages, tools and parameters |
| `results/` | Historical results from the original harness |
| `runs/` | Model folders with per-scenario outputs and the original batch exports under `history/` |
| `replay.py`, `scoring.py`, `smoke.py` | Dispatch accounting, scoring and deterministic smoke checks |

The file editor, engineer loop, tracer and both trace viewers live in the repo root package `shared/` so that CAID, STORM and Prism use the same code. The engines import `shared.tools` and `run.py` puts the repo root on the import path.

Both engines expose `run(scenario, llm)` and return the final files, the step where a conflict was detected, the actors notified, and counters that the oracles read.

## Scripted scenario replay

A scheduled write submits the supplied content even if it matches a stale snapshot. STORM takes the version from the referenced read or write, including missing files and the initial repository. Without an explicit reference it uses the actor’s last view or first-access behavior. CAID applies the bytes in the actor’s isolated worktree. A declared shell write bypasses STORM. Searches run against the fixture and duplicate dispatches include an attempted edit that returned an error. A completed operation means its handler returned. The result records whether it succeeded.

Each editing actor has a recovery conversation that records its tasks and scripted observations. A scripted `read` becomes a view call in the conversation, and `based_on` 0 gives the actor a view of the initial file. During recovery the engineer can use the `file_editor` commands view, create, str_replace and insert. It works until it answers without a tool call or reaches 50 iterations.

## Tracing

Every run writes `trace.jsonl` in its output directory, one line per span. A span has an id, a parent id, a type, a name, a start time, a duration, a status and attributes. Lines are written when a span closes, so children appear before their parent.

| Type | What it covers | Main attributes |
|---|---|---|
| WORKFLOW | The whole run, then one scenario under one baseline | model, temperature, seed, pass or fail, detect step, notified actors, calls, tokens |
| TASK | A scheduled step or scoring | step number, actor, operation, path and oracle failures |
| OPERATION | A scheduled write or call | dispatch, completion and outcome |
| AGENT | One engineer loop, including a CAID conflict round | actor, iterations used, how it ended |
| CHAT | One model call | model, prompt hash, cache hit, tokens, stored model latency, full messages and reply |
| TOOL | One `file_editor` call, scripted reads included | arguments, result text, whether it was rejected |
| COORD | A STORM coordinator decision | expected and current version, accept or reject, stale files, notified actor |
| MERGE | A CAID merge | each attempt with conflict files and stash pop exit code, and the outcome |

The span duration is measured time in this run. On a CHAT span a cache hit replays the original model time in `model_latency_s`, which is unknown for calls cached before timing existed. The first live call also includes one time client setup in its span duration. Git commands are not traced one by one.

```
WORKFLOW  run
 '-- WORKFLOW  <scenario> / <baseline>
      |-- TASK   t=3 A write config.py
      |    |-- OPERATION  scheduled write
      |    |    |-- COORD  check and possible rejection          (STORM)
      |    |    '-- AGENT  A recovery after rejection            (STORM)
      |    '-- MERGE  merge A, then AGENT A conflict round        (CAID)
      '-- TASK   score oracles
```

To view the current runs for this model in the terminal, run `uv run python shared/view_trace.py --output-dir baseline/runs/qwen3-coder-30b`. Append an incident ID and optional depth to inspect its events.

To open the baseline runs in Streamlit, run `uv run streamlit run shared/viewer_app.py -- --output-dir baseline/runs/qwen3-coder-30b`. Both viewers accept one scenario folder, a model folder, or a historical batch export. Omit `--output-dir` to browse baseline, Prism, and TinyAgent together.

## Diagrams

CAID as implemented in `caid/engine.py`

```
 SCENARIO TIMELINE (steps in fixed order)
   |
   |  scheduled edits                      external_edit (user, editor, other)
   v                                                  |
 +-------------+  +-------------+                     |
 | actor A     |  | actor B     |                     |  written straight into the
 | wt_A        |  | wt_B        |                     |  main checkout, no worktree
 | branch      |  | branch      |                     |
 | agent_A     |  | agent_B     |                     |
 +------+------+  +------+------+                     |
   tools act on its own worktree only, never rejected |
        |  merge when the actor                        |
        |  finishes (last step or land)                |
        v                                              v
 +--------------------------------------------------+
 | main repo, branch main  (HEAD + working tree)    |
 +--------------------------------------------------+

 merge(actor)
   git add -A and commit in the worktree     (nothing new -> skip)
   main tree dirty?  -> git stash
   git merge agent_X --no-edit
    |-- clean ----> git stash pop if needed, record restoration conflicts
     '-- CONFLICT -> detected = t, actor notified, conflicts + 1
                     git merge --abort, stash pop
                     git merge main run in wt_X     (markers land in the files)
                     engineer re-run with the conflict prompt, edits the files
                     check resolved files, commit and retry if resolved
```

STORM as implemented in `storm/engine.py`

```
 actors A, B, C   each has a cache of content and version per file
        |
        |  scheduled writes and recovery edits
        v
 +--------------------------------------------------------------+
 | coordinator  version[path] (starts at 1, only its writes bump)|
 |  expected = actor's cached version of the target             |
 |  stale    = other files in the actor cache whose version moved|
 |                                                              |
 |  tracked target with version != expected,  OR  stale ?       |
 |     no  -> write the whole file, version + 1, cache updated  |
 |     yes -> REJECT  detected = t, actor notified              |
 |            observation with diff and current content         |
 |            cache[path] = current file, stale files dropped   |
 |            the engineer replans and edits again              |
 +------------------------------+-------------------------------+
                                v
                 ONE shared workspace (a dir plus git repo)

 outside the coordinator
   external_edit | git commit (per-session index) | checkout -f | revert
 view     refreshes the actor cache from disk
 declare  ignored      land  no counterpart
```

Shared tool module in `shared/tools.py`

```
                          shared/tools.py
 +------------------------------------------------------------------+
 |  MAX_ITER = 50        iteration cap per engineer (CAID and STORM) |
 |                                                                  |
 |  TOOLS                 the file_editor tool schema for the model  |
 |    commands            view | create | str_replace | insert       |
 |    parameters          path, file_text, old_str, new_str,         |
 |                        insert_line                                |
 |                                                                  |
 |  HELPERS (pure functions, no mechanism logic)                     |
 |    locate(base, alias, shown, root)                               |
 |        absolute path from the model -> (relative text, Path)      |
 |        or (None, None) when it points outside the workspace       |
 |    listing(shown, dir)     directory view, 2 levels, no hidden    |
 |    cat_n(path, content)    numbered file view like cat -n         |
 |    edit_content(args, old) str_replace or insert applied to text  |
 |        returns (new text, None) or (None, error text)             |
 |                                                                  |
 |  class Agent               one engineer conversation              |
 |    msgs                    message list sent to the model         |
 |    say(text)               add a follow up task from the manager  |
 |    observe(args, out)      record a scripted tool call and result |
 |    run(llm, execute)       the loop below                         |
 +------------------------------------------------------------------+
```

Engineer loop in `Agent.run`

```
 Agent.run(llm, execute)
   |
   |  used < 50 ?  no ----------------------------------> stop
   v  yes
 llm.chat(msgs, TOOLS)  ----> assistant message
   |
   |  tool calls in the reply ?
   |-- no  --> keep the reply, stop (the engineer is done)
   '-- yes --> for each call
                 parse the JSON arguments
                 bad JSON or missing command or path --> error text
                 else execute(name, args)  <-- supplied by the engine
                 append the result as a tool message
               back to the top of the loop
```

How the engines plug into the shared module

```
     shared/tools.py                 engine supplies execute()
 +-------------------+          +--------------------------------+
 | locate  listing   |<---------| caid/engine.py  tool()         |
 | cat_n             |          |   acts on the engineer worktree|
 | edit_content      |          |   never rejects a write        |
 | TOOLS             |          +--------------------------------+
 | Agent  loop       |          +--------------------------------+
 |                   |<---------| storm/engine.py  tool()        |
 +-------------------+          |   asks the coordinator first   |
        ^                       |   rejects stale writes         |
        |                       +--------------------------------+
        |  llm.chat is in run.py (cached model call plus trace)
```

`shared/tools.py` contains the model-facing editor and agent loop. Each engine handles the resulting calls against its workspace.

## Mapping decisions

- Tasks. `data/test` has no actor task, so `tasks.yaml` holds one sentence per step, written from the scripted content versus the view it was based on.
- Recovery. Both baselines run the scenario’s scheduled writes, edit calls and searches. The LLM handles CAID merge conflicts and STORM write rejections.
- Prompts. The engineer prompts, the CAID conflict prompt and the STORM coordination note follow the original text. The commit0 specific parts (function stubs, test command) are dropped because scenarios have no tests. Workspace paths are fixed text so cache keys do not depend on temp folders.
- No terminal tool. The replay runs the git steps the original engineers run themselves, namely the commit when an engineer finishes, `git merge main` before a conflict round, and `git add` plus `git commit` after it. The CAID conflict prompt says so, and the original word master is main.
- Paths. Tool paths are absolute under a fixed root such as `/workspace/<scenario id>`. A path that resolves outside the workspace is refused, and viewing a directory lists it two levels deep, as the original tool does.
- Symlinks. The loader rewrites the link folder to its target. STORM keys on the raw path text like its code, so it sees two files, while CAID uses the resolved path.
- CAID. An engineer is merged at its last step or its land step. The paper's test gate is absent from the code and scenarios have no tests, so the only gate is that a commit exists. External edits hit the main checkout, which is stashed and popped around the merge. Checkout and revert act on the engineer's own worktree, and a blob_copy land becomes a git merge.
- STORM. Only coordinator writes advance a version. Commit, `checkout -f` and a whole worktree revert run unmediated in the shared workspace, and `land` has no counterpart. A write with no earlier view reads fresh.
- Sampling. Temperature 0 and seed 1234 are used so reruns are reproducible. The originals pass only model, key and base URL, so they use the SDK default.
- Scoring. Final files and detection deadlines follow `expected`. Additional oracles check properties such as committed contents and duplicate work. Two append fixtures explicitly permit either order. The scorer checks the requested notification recipients and removes actor intent comments before comparing contents. Criteria use only applicable scenarios in their denominators. Repair completion records whether an engineer submitted a repair. Preservation checks the resulting content independently.
- Cost. Input and output tokens are grouped by initial work and repair. Live model seconds sum only calls executed in that run. Cached usage remains in token totals. Serial replay cannot establish concurrent wall time or savings from an earlier detection policy.

## Cross-check against the papers and source code

CAID, source paths are in `JiayiGeng/CAID`

| Aspect | Paper or code | Benchmark implementation | Assessment |
|---|---|---|---|
| Worktree per engineer | `git worktree add` in `core/manager.py` line 417 | Real worktrees from the base commit | Matches |
| Integration | `git merge <branch> --no-edit` at line 476, run by the manager, no rebase | Same command | Matches |
| Stash around merge | `git stash` at line 457 and `git stash pop` at line 465 | Stash when tracked files are dirty, pop result ignored | Matches |
| Conflict handling | The engineer receives the conflicted file list after the manager aborts the merge | The harness stages a repair only if conflict markers have been removed. A failed stash restoration is recorded separately | Adapted for observable integration outcomes |
| Rounds | `max_rounds_chat` is 2 (`core/subagent.py` line 26, `config.py`), the first task is round one | One conflict round | Matches |
| Engineer | A tool using agent with up to 50 iterations (`subagent_max_iterations`) | `file_editor` loop capped at 50 per engineer, no terminal | Simplified |
| Prompts | `prompts/commit0.yaml` subagent_prompt, followup_prompt and conflict_resolution | Same wording, commit0 specifics dropped, git steps run by the replay | Close |
| Test gate | The paper says merges follow explicit merge and test validation. The code has no such gate | A commit must exist, because scenarios carry no tests | Paper and code differ, the code is followed |
| Task split | An LLM manager assigns disjoint files to engineers | The scenario fixes actors and files, there is no manager | Simplified |
| Merge timing | As each engineer finishes, in completion order | At the actor's last step or land step | Mapped from the timeline |
| Sampling | SDK default, only model, key and base URL are passed | Temperature 0, seed 1234 | Differs by choice |
| File tool | The OpenHands `file_editor` with commands view, create, str_replace, insert and undo_edit, absolute paths | Same tool without undo_edit and view_range, directories list two levels deep, paths outside the workspace are refused | Simplified |
| Terminal | Engineers also run git and tests themselves | No terminal, the replay commits when an engineer finishes, runs `git merge main` before a conflict round, and runs `git add` and `git commit` after it | Simplified |
| Workspace wording | The engineer prompt says all engineers share one directory although each has its own worktree | Kept as written | Matches the original text |
| Workspace path | Worktrees live at `/workspace/<repo>_worktree_<id>` (`tasks/commit0.py`) | Same format with the scenario id as repo, fixed text so cache keys are stable | Matches |
| Unfinished work | When an engineer ends without a commit the manager commits for it and merges with `-X theirs` (`core/manager.py`) | Not modeled, the replay commits at the end and merges normally | Simplified |
| Unresolved conflicts | Handed to the manager final review | Not modeled, the merge is left out of main after the conflict round | Simplified |
| External editor, checkout, revert, commit | Not CAID concepts | External edits go to the main checkout and the others act on the engineer's worktree | Invented mapping |

STORM, source paths are under `multiagent_sync/` in `RISE-X-Lab/STORM`

| Aspect | Paper or code | Benchmark implementation | Assessment |
|---|---|---|---|
| Version counter | A tracked file starts at version 1 and the coordinator increments it on write | Startup files and newly discovered existing files begin at version 1. Views expose the version | Matches |
| Reject rule | `target_conflict = state.version != expected_version` at line 341, plus `_check_snapshot` at 246 and the reject at 346 | Same two conditions | Matches |
| Read set | The executor sends its read versions as the snapshot (`mgr_tools.py` lines 337, 432, 503) | The actor cache is the read set | Matches |
| Create on a new path | `create` sends expected version 0 (`mgr_tools.py` line 336) | Same | Matches |
| Edit tool | `str_replace` and `insert` apply to the cached content, then the whole file is written | Same | Matches |
| Rejection message | `_conflict_diff` gives a diff, stale dependencies, a replan instruction and the full current content | Same text, the reservation line left out | Matches |
| After a rejection | The cache refreshes to the current file and stale dependencies are dropped | Same | Matches |
| Retry count | No counter, the agent keeps working up to its 50 iterations | Same budget | Matches |
| Prompts | `STORM/prompts/commit0.yaml` subagent_prompt and `_build_coord_note` with the intent comment rules | Same wording, commit0 specifics dropped | Close |
| Out-of-band edits | The content hash is stored but never compared, so the coordinator cannot see them | Invisible, no version change | Matches |
| Git, shell, revert | Not mediated | Applied straight to the workspace | Matches |
| Reservation | A rejected agent gets a 30 second reservation (`RESERVATION_TIMEOUT`, line 27) | Not modeled | Simplified |
| Manager agent and task split | Part of the paper's system | Not modeled | Simplified |
| Sampling | SDK default | Temperature 0, seed 1234 | Differs by choice |
| File tool | The OpenHands editor bridged to the Manager, `undo_edit` disabled | Same tool without view_range, directories list two levels deep and stay out of the read set, paths outside the workspace are refused | Simplified |
| Path keys | Textual only, no realpath (`_normalize_path` in `mgr_tools.py`), so two spellings of one file are two keys | Same | Matches |
| Notifications | The executor never registers a context, so other agents are not told of a change and learn at their next write | Only the rejected writer is notified | Matches |
| Intent comments | Prompt level rules only, the Manager never reads the comments | Same rules in the prompt, and the scorer drops those comment lines before comparing files | Scoring adaptation |
| Parallel calls | One tool call at a time per agent by default | Calls of one engineer run in sequence | Matches |
| Per-session git index | Not part of STORM | Used only when a scenario sets it | Scenario feature |

## Sources

| Baseline | Paper | Code |
|---|---|---|
| CAID | [Effective Strategies for Asynchronous Software Engineering Agents](https://www.alphaxiv.org/abs/2603.21489) (arXiv 2603.21489) | [JiayiGeng/CAID](https://github.com/JiayiGeng/CAID) |
| STORM | [Multi-agent Collaboration with State Management](https://www.alphaxiv.org/abs/2605.20563) (arXiv 2605.20563) | [RISE-X-Lab/STORM](https://github.com/RISE-X-Lab/STORM) |

Only the concurrency mechanism and the prompt text of each source repo were reimplemented. No code was copied and no source pipeline was run.
