#set document(
  title: "Prism, Concurrency Control for Coding Agents",
  author: ("Hasan Masum", "Mehreen Rashid"),
)
// NeurIPS look in plain Typst, following neurips_2026.sty. Letter paper, 5.5 by 9 inch text block, Times 10pt on 11pt lines.
#set page(
  paper: "us-letter",
  margin: (x: 1.5in, top: 1in, bottom: 1in),
  // page 1 carries the notice line in place of a page number, as the style file does
  footer: context if here().page() == 1 {
    align(left, text(size: 8pt)[IS 755 Advanced AI, Final Project Report, UMBC, Fall 2026.])
  } else {
    align(center, counter(page).display())
  },
)
#set text(font: ("Times New Roman", "New Computer Modern"), size: 10pt)
// leading plus cap height gives the 11pt baseline, spacing adds the 5.5pt parskip
#set par(justify: true, leading: 0.45em, spacing: 0.45em + 5.5pt)
#set heading(numbering: "1.1")
#show heading: it => {
  let (size, above, below) = if it.level == 1 { (12pt, 1.5em, 1.0em) } else { (10pt, 1.3em, 0.8em) }
  set text(size: size, weight: "bold")
  block(above: above, below: below, sticky: true, {
    if it.numbering != none { counter(heading).display(it.numbering); h(1em) }
    it.body
  })
}
#set figure(placement: top, gap: 7pt)
#set figure.caption(separator: [. ])
#show figure.where(kind: table): set figure.caption(position: top)
// short captions are centered, long ones are justified, as LaTeX does
#show figure.caption: it => layout(size => if measure(it).width > size.width { align(left, it) } else { it })
#show table: set text(size: 8.5pt)
#show bibliography: set text(size: 9pt)
#show bibliography: set par(spacing: 0.8em)
#set table(stroke: none, inset: (x: 4pt, y: 3pt))
#show table.cell.where(y: 0): strong
#show link: set text(fill: rgb("#1c5cab"))
// the times package sets \texttt in Courier at the size of the text around it
#show raw: set text(font: ("Courier New", "DejaVu Sans Mono"))
#show raw.where(block: false): set text(size: 10pt)
// keep a code span on one line so justification does not stretch or split it
#show raw.where(block: false): box
#show table: it => { show raw.where(block: false): set text(size: 8.5pt); it }

#let toprule = table.hline(stroke: 0.8pt)
#let midrule = table.hline(stroke: 0.4pt)

// draw.io appends a fallback notice for viewers without foreignObject support. Drop it.
#let svg(path, width) = image(
  bytes(read(path).replace(regex("<switch><g requiredFeatures[^>]*/><a [^>]*>.*?</a></switch></svg>"), "</svg>")),
  format: "svg",
  width: width,
)

// Title block from the style file, a 4pt rule, the title, a 1pt rule, then the authors.
#v(0.1in)
#line(length: 100%, stroke: 4pt)
#v(0.25in, weak: true)
#align(center, text(size: 17pt, weight: "bold")[Prism: Concurrency Control for Coding Agents])
#v(0.29in, weak: true)
#line(length: 100%, stroke: 1pt)
#v(0.09in + 12pt)
#align(center, grid(
  columns: (1fr, 1fr),
  [*Hasan Masum*\ University of Maryland, Baltimore County\ #raw("hmasum1@umbc.edu")],
  [*Mehreen Rashid*\ University of Maryland, Baltimore County\ #raw("mrashid2@umbc.edu")],
))
#v(0.3in)

#align(center, text(size: 12pt, weight: "bold")[Abstract])
#pad(x: 0.5in)[
  Developers now run several coding agent sessions on one repository at the same time, and one session can silently destroy the work of another. We study this problem through 24 verified concurrency failures mined from the issue trackers of six coding tools, each converted into a replayable scenario. Existing designs such as CAID, which isolates every agent in a git worktree and merges at the end, and STORM, which shares one workspace and rejects stale writes, do not account for edits made outside their own agents, such as an edit by the user or by a session of a different coding agent. To address this gap, we present Prism (Parallel Repository Isolation and State Management), a coordinator that combines worktree isolation, sync and overlap notification, freshness validation, an LLM recovery agent and merge free integration. We compare Prism with CAID and STORM as baselines. In a controlled evaluation on all 24 scenarios with Qwen3 Coder 30B, Prism passes 15 scenarios, against 6 for STORM and 4 for CAID, detects the conflict in time in 18 scenarios, and spends 5,998 tokens per passed scenario, the lowest of the three. Prism never fails a scenario that either baseline passes. We further connect Prism to two real agent runtimes, TinyAgent and the pi coding agent, where the coding agent writes its own edits. Under these runtimes Prism passes 14 and 13 of the 24 scenarios.
]

= Introduction

Coding agents such as Claude Code @claudecode, Codex @codexcli, Gemini CLI @geminicli and OpenCode @opencode are LLM based tools that read a repository, plan a change and carry it out by editing files through tool calls, with little human supervision. As these agents take on larger tasks, developers increasingly run several agent sessions in parallel on a single repository, and many combine different products within one project. Parallel sessions shorten development time, but they also expose each session to edits it did not make, and one session can overwrite the work of another without any warning. Users report a subagent reverting hours of work in Claude Code @cc43138 and two Codex sessions losing uncommitted changes in a shared worktree @codex38541. Beyond lost work, late discovery of conflicts wastes tokens, since overlapping agents are noticed only after both have edited @codex36719, and aborting an agentic transaction can cost up to 100.3K tokens @atcc. Studies at the repository level find the same pattern. Merge conflicts occur in 41.7% of pull request pairs from different agents, compared with 19.8% for pairs from the same agent @aidevpop, and two agents working together perform about 30% worse than a single agent @cooperbench.

The most common failure in our study is the stale write, which @fig-pi illustrates with Pi issue 2327 @pi2327. Two parallel sessions read `app.py`, in which TIMEOUT is 30 and PORT is 8000. The first session raises TIMEOUT to 60. The second session, still working from its earlier read, then changes PORT to 8080, and its edit sets TIMEOUT back to 30. Neither session receives a warning. The lost change does not always come from another agent session, since a user or another program can also edit the file directly. In OpenCode issue 30765 @oc30765, an outside editor changes the file while the agent still holds an old copy, and the agent's later write of the whole file erases that change.

#figure(
  svg("/docs/diagram/scenario/pi-2327.svg", 62%),
  caption: [A lost update from Pi issue 2327 @pi2327. Both sessions read the original `app.py`, and the second write, built on the old read, reverts TIMEOUT to 30.],
) <fig-pi>

We study several sessions that read and write shared files of one repository. A write to a file is stale if the file changed after the session last read it. A correct coordinator must keep every change, detect the overlap by a known step, notify the affected sessions, and spend few tokens on recovery. Existing work addresses this problem with two main approaches. The first is worktree isolation, which gives each session its own copy of the repository and merges the results afterwards. CAID follows this approach, but it finds conflicts only when the work is merged @caid. The second is shared workspace coordination, where all sessions edit one workspace and a coordinator rejects stale writes as they happen. STORM follows this approach, but it gives no isolation between sessions @storm. Moreover, both designs track only the edits of their own agents, so they miss changes made by the user or by a session of a different coding agent. To address this gap, we present Prism, a coordinator that tracks every change to the shared repository, whatever its source. Prism combines isolation, early notification, write time validation, LLM recovery and merge free integration. In summary, we make the following contributions.

+ A benchmark of 24 concurrency failures verified in six coding tools.
+ An evaluation of two existing approaches our benchmark, worktree isolation as in CAID @caid and shared workspace coordination as in STORM @storm.
+ Prism, a coordinator that also tracks edits made outside its own agents. Prism passes 15 of the 24 scenarios, compared with 6 for STORM and 4 for CAID.
+ Adapters that connect Prism to two real agent runtimes, TinyAgent @tinyagent and the pi coding agent @pi, evaluated on the full benchmark.

= Related Work

Failures reported in practice are mostly stale state overwrites. Reported cases include lost parallel edits in Pi @pi2327 and Gemini CLI @gemini29078, a background task overwriting later edits @cc79354, and a patch applied after a permission prompt without a new check @oc31776. Other reports describe late conflict discovery @codex36719 and false line level merge conflicts that waste tokens @codex13554. These failures resemble classical concurrency anomalies such as lost updates and stale reads, as a recent position paper argues @position, and studies of popular multi agent systems report failure rates between 41% and 86.7% @mast.

Existing mitigations follow two main approaches. The first is worktree isolation, which gives each agent its own worktree and merges the results afterwards. CAID follows this design and gains 25.6 points on PaperBench, but conflicts still surface only at merge time @caid. Loreley, which evolves programs at repository scale, likewise gives each agent its own worktree and finds conflicts at merge @loreley. The second approach is shared workspace coordination, where all agents edit one working directory and a coordinator detects conflicts as they happen. STORM rejects a write when a file the agent has read has since changed, and it outperforms a worktree baseline by 18.7 points on Commit0 Lite @storm @commit0. CodeCRDT converges concurrent text edits without merge failures, yet 5 to 10% of its results still contain semantic conflicts @codecrdt, and AgentRoom adds file claims over a shared CRDT filesystem @agentroom.

Other studies add a control layer on top of either approach. Claim Plane asks agents to declare their intended changes before they write. This raises pair success from 23.3% to 50.0%, but 96.7% of executions then run one after another @claimplane. CoAgent notifies an affected agent so that it can repair its own plan, and it stays within 5% of serial correctness @coagent. Each of these techniques covers only one stage of the problem. Most of them are also evaluated in a harness controlled by their authors, which reports task success but not the tokens lost to late detection. In addition, CAID and STORM track only the edits of their own agents, so they do not account for changes made by the user or by a session of a different coding agent. To our knowledge, no prior work combines isolation, write time validation, early notification and repair in one coordinator that also handles such changes. Prism is designed to fill this gap.

= Benchmark

== Issue mining

We mined the public issue trackers of Claude Code @claudecode, Codex @codexcli, Gemini CLI @geminicli, OpenCode @opencode, Cline @cline and Pi @pi for reports in which concurrent sessions, subagents, parallel tool calls or external processes damage shared code, the working tree or git state. We read each candidate in full and kept it only if it describes a genuine concurrency failure, following the issue mining method of the study of faults in agentic AI @faults. This gave 24 verified reports, 18 bug reports and 6 feature requests that describe a failure. @tab-tools shows the split by tool, and we reproduced every report in its source tool.

#figure(
  table(
    columns: (auto, auto, auto, auto, auto, auto),
    align: center,
    toprule,
    [Claude Code], [Codex], [OpenCode], [Gemini CLI], [Cline], [Pi],
    midrule,
    [6], [6], [5], [3], [2], [2],
    toprule,
  ),
  caption: [Verified reports per tool, 24 in total.],
) <tab-tools>

We characterized the reports in three ways. By interleaving, 18 reports are stale overwrites, 2 are late detection, 2 are merge overhead and 2 are redundant parallel calls. Following the framing of STORM @storm, we also gave each report one or more categories, namely delayed for delayed conflict detection, stale for a stale read or stale dependency, and merge for merge overhead. Nineteen reports are stale, four are delayed and three are merge, and two reports carry two labels. By setting, 17 reports involve several sessions or tool calls of one coding agent, 4 involve an external process and 3 involve a human user editing in parallel. 

== Scenario format

A report is only a written description, so we converted each report into one YAML scenario named after the tool and the issue number. A scenario describes a small synthetic repository, the actors, a timed list of steps and the result that a correct mechanism must produce, so every approach is judged on identical input. We copied the metadata from the report and wrote the repository, the steps and the oracles ourselves, keeping them as small as the report allows. A validator checks that every report has a scenario whose title, kind, category and interleaving match the source, that ids are unique, that every step names a declared actor and a known operation, and that every scenario has at least one oracle. @tab-fields lists the fields.

#figure(
  table(
    columns: (auto, 1fr),
    align: (left, left),
    toprule,
    [Field], [Meaning],
    midrule,
    [id], [Unique name of the scenario, equal to the tool and issue number.],
    [source], [Provenance of the report, namely tool, repository, issue number, link, title, opening date, open or closed state and kind (bug or feature).],
    [category], [Failure group, one or more of delayed (conflict found late, tokens wasted), stale (write based on an out of date read) and merge (merge overhead or false conflicts).],
    [interleaving], [Pattern of the race, for example stale overwrite, late detection, merge overhead or redundant parallel call.],
    [setting], [Who collides, either sessions of one tool, an agent and a user, or an agent and an external process.],
    [shared\_resource], [The state the actors contend for, such as a source file, the working tree or the git index.],
    [actors], [The participants, each with an id and a role such as session, subagent, user or background task.],
    [repo], [The starting repository, with file contents and git settings such as branch and whether worktrees are used.],
    [steps], [The ordered timeline. Each step has a time t, an actor, an operation (read, write, commit, revert, checkout, external edit, wait, land, call or declare), a path, optional content and based\_on, the step whose read the write derives from.],
    [expected], [What a correct mechanism must achieve, namely whether the conflict must be detected, by which step, who must be notified and the expected final files.],
    [oracle], [Machine checkable assertions such as no lost update, file equals, detected by a step, no redundant call or maximum edits before detection.],
    [failure\_baseline], [One sentence stating what silently goes wrong without protection.],
    [proposed\_fix], [The remedy suggested in the report thread, kept for reference.],
    toprule,
  ),
  caption: [Fields of a test scenario.],
) <tab-fields>

@lst-example shows the scenario for OpenCode issue 30765, and @fig-oc draws the same timeline. The agent reads `app.py` at step 1, an outside editor sets PORT to 8080 at step 2, and at step 3 the agent writes the whole file from its step 1 read with TIMEOUT raised to 60. The write sets based\_on to 1, so a correct mechanism knows it was built on a read that is no longer current. The expected block asks for detection by step 3 and a final file that keeps both TIMEOUT = 60 and PORT = 8080, and the two oracles fail whenever either change is lost or the conflict is missed.

#figure(
  align(left, block(width: 100%, inset: 6pt, stroke: 0.4pt + luma(160), radius: 2pt, text(size: 7.5pt, raw(lang: "yaml", block: true,
"id: opencode-30765
source: {tool: OpenCode, repo: anomalyco/opencode, issue: 30765, kind: bug, state: closed}
category: [stale]
interleaving: stale-overwrite
setting: agent-external
shared_resource: source file
actors: [{id: agent, role: agent}, {id: other, role: other-writer}]
repo:
  files: {app.py: \"TIMEOUT = 30\\nPORT = 8000\\n\"}
  git: {branch: main, worktrees: false}
steps:
  - {t: 1, actor: agent, op: read, path: app.py}
  - {t: 2, actor: other, op: external_edit, path: app.py, content: \"TIMEOUT = 30\\nPORT = 8080\\n\"}
  - {t: 3, actor: agent, op: write, path: app.py, tool: write, based_on: 1,
     content: \"TIMEOUT = 60\\nPORT = 8000\\n\"}
expected:
  must_detect: true
  detect_by_step: 3
  final_files: {app.py: \"TIMEOUT = 60\\nPORT = 8080\\n\"}
oracle:
  - {type: no_lost_update, path: app.py, contains: [\"TIMEOUT = 60\", \"PORT = 8080\"]}
  - {type: detected_by, step: 3}
failure_baseline: The write tool replaces the whole file although edit would have used writeIfUnchanged."
  )))),
  caption: [Scenario for OpenCode issue 30765, with the source block shortened.],
  kind: raw,
) <lst-example>

#figure(
  svg("/docs/diagram/scenario/opencode-30765.svg", 62%),
  caption: [The OpenCode issue 30765 timeline @oc30765. The outside edit of PORT is reverted by the agent's whole file write.],
) <fig-oc>

= Baselines

We selected CAID and STORM as baselines. Each represents one of the two main approaches, both report gains on Commit0 @commit0, and both are described in enough detail to rebuild. We adpoted and implemented the concurrency mechanism of each baseline. Both baselines replay the steps of each scenario exactly as written. The LLM is called only when a baseline asks an agent to recover from a conflict, and it then uses a simple file editing tool to view and change files.

== CAID, worktree isolation

CAID @caid splits a task between a manager agent and several engineers. An engineer is an LLM coding agent that works on the part of the task the manager assigns to it, and in our replay each agent session of a scenario acts as one engineer. CAID gives every engineer its own git worktree created from the base commit. When an engineer finishes, the manager commits its work and merges the engineer's branch into main with git. If the main checkout has uncommitted changes, the manager stashes them before the merge and pops them afterwards, and as in the original code the result of the pop is ignored. A merge conflict is handed to the engineer for one conflict round. @fig-caid shows the OpenCode case under CAID. The agent writes TIMEOUT = 60 in its worktree while the outside edit of PORT lands in main. The manager stashes main, merges cleanly and pops the stash, and the pop fails and leaves conflict markers that nobody checks. The conflict is never detected and no LLM call is made.

#figure(
  svg("/docs/diagram/caid.svg", 100%),
  caption: [OpenCode issue 30765 under CAID. The merge is clean, but the stash pop leaves conflict markers that are never detected.],
) <fig-caid>

== STORM, shared workspace coordination

STORM @storm keeps one shared workspace and a version counter per file. Every write carries the version the agent expects, and the coordinator rejects it when the target version differs or when any file in the agent's read set has moved. A rejected agent receives a diff and the current content, its cache is refreshed, and it replans. Only coordinator writes advance a version, because STORM stores a content hash but never compares it, so commits, checkouts, reverts and outside edits are invisible to it. @fig-storm shows the consequence. The outside editor bypasses the coordinator, the version of `app.py` stays at 1, and the agent's stale write is accepted, which loses the PORT = 8080 edit without any detection.

#figure(
  svg("/docs/diagram/storm.svg", 100%),
  caption: [OpenCode issue 30765 under STORM. The outside edit does not move the version, so the stale write is accepted at v1.],
) <fig-storm>

= Prism

Prism, short for Parallel Repository Isolation and State Management, is a coordinator that sits outside every session and mediates all file writes. Unlike CAID and STORM, it also watches the shared repository for edits made outside its own agents, such as an edit by the user or by a session of another coding agent. @fig-prism shows the architecture and @tab-mech summarizes its five mechanisms in the order in which a write flows through them.

#figure(
  svg("/docs/diagram/prism/prism.svg", 100%),
  caption: [Prism architecture. Sessions propose writes with the version they expect (1). Fresh writes are accepted and committed to main (2, 3). Stale writes are rejected with a diff, the worktree is refreshed and the recovery agent resubmits (4 to 7). Sync sees outside edits after every step and overlap notification warns readers early (8 to 11).],
) <fig-prism>

#figure(
  table(
    columns: (auto, 1fr),
    align: (left, left),
    toprule,
    [Mechanism], [Role],
    midrule,
    [Worktree isolation], [Each session edits its own copy of the repository, created as a separate git worktree.],
    [Sync and notification], [Spots every change in main, even outside edits, and warns every session that read the file.],
    [Freshness validation], [Blocks a write built on an old version of its target or of any file the session read.],
    [Recovery agent], [An LLM rewrites the blocked edit on top of the current file and resubmits it.],
    [Integrate], [Commits the accepted file to main, so no git merge is needed.],
    toprule,
  ),
  caption: [The five mechanisms of Prism.],
) <tab-mech>

*Worktree isolation.* Each session that is not an outside editor works in its own worktree on its own branch. The worktree holds the files the session viewed or wrote, so the edits of one session cannot interleave with those of another before validation.

*State store.* A shared store keeps a version and a content digest for every file, the edit intent each session declared, and an edit log. A file found at startup is version 1, and every validated write or outside change adds one. Each log entry records a sequence number, the step, the actor, the path, the new version, the digest and whether the version came from a write or from outside. The store is the only thing the coordinator needs to know about a session.

*Sync and overlap notification.* After every step the coordinator compares the digest of every file in the main checkout with the stored one, much like a file watcher. An outside edit therefore becomes a new version at its own step, which STORM cannot see and CAID sees only at merge time. A session is notified when a validated write or an outside edit moves a file it read, when a write lands on a file it declared, and when another session declares the same path. The notice joins the session's conversation, and the first notice sets the detection step.

*Freshness validation.* Every proposed write passes the two rules of STORM. The target version must equal the version the session expects, and no file in its read set may have moved. Unlike STORM, a write with no earlier view is not treated as a fresh read. The session's worktree holds the base files at version 1, so that snapshot is its view and a later change to the file makes the write stale. Shell and other tool writes are validated in the same way, because they reach main only through the coordinator.

*Recovery agent.* A stale write is rejected with a diff and the current content, and the writer's worktree is refreshed to the current file. The recovery agent, an LLM with the same file editing tool as the baselines, then revises the blocked change on that copy, with every earlier notice already in its context, and resubmits it through validation again. Recovery runs only after a rejection, because only then does a proposed change exist to revise.

*Integrate.* A validated write is copied into the main working tree and committed on its own. Because validation guarantees that the write builds on the current version, Prism never runs a git merge and never leaves conflict markers.

@fig-prism-oc replays the OpenCode case under Prism. The agent views `app.py` at version 1. The outside edit of PORT lands in main, and sync records version 2 and detects the overlap at step 2, one step earlier than the scenario requires, queuing a notice for the agent. The agent's stale write still expects version 1, so validation rejects it and refreshes the worktree to version 2. The recovery agent works on that copy with the notice in context, and its revised write with TIMEOUT = 60 passes validation as version 3. The final file keeps both edits.

#figure(
  svg("/docs/diagram/prism/prism-opencode-30765.svg", 100%),
  caption: [OpenCode issue 30765 under Prism. The outside edit is detected at step 2, the stale write is rejected, and the recovery agent produces version 3 with TIMEOUT=60 and PORT=8080.],
) <fig-prism-oc>

== Integration with real agent runtimes

The controlled evaluation fixes every edit in advance and calls the model only for recovery. To test Prism when the coding agent writes its own edits, we connected the same coordinator to two agent runtimes. In both, each actor works in a temporary git worktree, the coordinator tracks the versions each actor has read, warns about overlaps and validates writes before publishing them to the shared branch, and the agent can reread a file and retry a rejected write.

*TinyAgent.* TinyAgent is a small agent runtime from the book An Illustrated Guide to AI Agents, distributed as a Python package (illustrated-agents) @tinyagent. Its loop builds the context, calls the model, makes one tool call and adds the result to memory. Because its tools and memory are replaceable, a small adapter suffices, as @fig-tinyagent shows. A managed tool layer (ManagedTools) passes every tool call to Prism, which declares the intent and proposes the write. A fresh write is committed to main, and a stale write is rejected with a diff that returns through the agent's tool memory (ToolMemory), so the next turn can revise it. A notice hook adds overlap notices to memory.

#figure(
  svg("/docs/diagram/integration/prism-tinyagent.svg", 100%),
  caption: [The PrismAgent adapter for TinyAgent. Solid arrows are tool calls and commits, dashed arrows are notices and rejections.],
) <fig-tinyagent>

*pi.* The pi coding agent @pi is a complete terminal coding agent. A small pi extension replaces its tools for reading, writing and editing a file (read, write and edit) with tools of the same names that go through Prism, and adds a tool for declaring the intent to edit a file (declare\_intent). Prism stays in Python, and the extension reaches it over a local HTTP port protected by a random token, as @fig-pi-int shows. An edit built on an old version is rejected and pi receives the difference and the current content. An accepted write becomes one commit on the current branch that touches only that file. In the benchmark each actor is its own pi process in RPC mode with a temporary configuration, so user settings are not used. pi keeps its own system prompt, which means its scores are not strictly comparable with those of TinyAgent.

#figure(
  svg("/docs/diagram/integration/prism-pi.svg", 100%),
  caption: [How pi connects to Prism. A pi extension forwards the file tools to the Python coordinator over a local bridge.],
) <fig-pi-int>

= Experimental Setup

*Model.* All results in this study use Qwen3 Coder 30B with temperature 0, and each scenario is run once per approach.

*Controlled evaluation.* CAID, STORM and Prism replay the same 24 scenarios with the same fixture loader, actor tasks, cached model wrapper, scoring and run layout, using fixed seed. Scheduled operations are submitted exactly as written, including writes built on stale reads, and the model is called only for recovery. Prism keeps its own reply cache, apart from the cache of the baselines.

*Integration runs.* TinyAgent (package version 0.1.1) and pi (version 1.7.0) run on the scripted timeline of each scenario, which supplies the starting files, the order of events and the pass criteria, but the coding agent writes the edits itself from the actor's task. These runs use temperature 0 without a fixed seed. 

*Metrics.* We report five main metrics, all over the 24 scenarios unless stated otherwise. _Pass rate_ is the share of scenarios in which every check holds. _Preservation_ is the share of scenarios whose final files keep every required change. _Detection_ is the share of scenarios in which the conflict is caught no later than the step its scenario requires. _Tokens per pass_ divides all LLM input and output tokens by the number of passed scenarios, so lower is better. _Repair success_ is the share of scenarios with at least one recovery that end in a pass.

= Results

== Comparison with baselines

@tab-main gives the five main metrics. Prism passes 15 of 24 scenarios, against 6 for STORM and 4 for CAID, and it holds the best value of every metric. It preserves every required change in 21 scenarios and detects the conflict in time in 18, while the baselines detect only 10 and 8. Prism makes more model calls than either baseline, 49 against 36 and 23, because it detects and therefore repairs more often, but it spends the fewest tokens per passed scenario, 5,998 against 8,344 for STORM and 14,576 for CAID.

#figure(
  table(
    columns: (auto, auto, auto, auto),
    align: (left, center, center, center),
    toprule,
    [Metric], [CAID], [STORM], [Prism (ours)],
    midrule,
    [Pass rate], [4/24 (17%)], [6/24 (25%)], [*15/24 (63%)*],
    [Preservation], [10/24 (42%)], [8/24 (33%)], [*21/24 (88%)*],
    [Detection], [10/24 (42%)], [8/24 (33%)], [*18/24 (75%)*],
    [Tokens per pass], [14,576], [8,344], [*5,998*],
    [Repair success], [4/12 (33%)], [6/8 (75%)], [*14/18 (78%)*],
    toprule,
  ),
  caption: [Main metrics of CAID, STORM and Prism on 24 scenarios, one run each. Bold marks the best value in a row.],
) <tab-main>

@fig-cat splits the pass rate by category. Prism gains most on stale writes, where it passes 13 of 19 scenarios against 6 for STORM and 4 for CAID. It also passes 2 of 3 merge scenarios and 1 of 4 delayed scenarios, where neither baseline passes a delayed scenario. A head to head comparison confirms that the gain comes without regressions. Prism passes 11 scenarios that CAID fails and 9 that STORM fails, and there is no scenario that a baseline passes and Prism fails.

#figure(
  svg("/analysis/output/1_pass_rate.svg", 85%),
  caption: [Pass rate by category. Prism gains most on stale writes, 13 of 19.],
) <fig-cat>

The timing of detection supports the same conclusion. Measured as the number of steps between the detection and the step the scenario requires (panel (a) of @fig-lead in the appendix), Prism detects on average 1.17 steps early, STORM detects exactly at the required step on average, and CAID detects 0.27 steps late. Prism is early because sync and overlap notification warn a session as soon as a file it read moves, while STORM learns of a conflict only at the next write and CAID only at merge time.

@fig-fail groups the failures by cause. The baselines fail mostly because they never detect the conflict, in 10 scenarios for CAID and 13 for STORM, since neither sees an outside edit in time. CAID also has 7 bad repairs, in which a repair runs but the final files still lose a required change. Prism's nine failures are three bad repairs (Claude Code \#79354, Codex \#55884 and OpenCode \#60509), three undetected races on git state (the shared git index of Claude Code \#90943, the checkout of Codex \#38541 and the whole worktree revert of OpenCode \#54026), two duplicate dispatches that Prism does not suppress (Cline \#7166 and Gemini CLI \#26643) and one false conflict (Codex \#13554). In the two undetected worktree cases isolation still keeps the committed files correct.

#figure(
  svg("/analysis/output/3_failure_causes.svg", 85%),
  caption: [Failure causes per approach. The baselines mostly miss detections, while Prism's failures are spread over repairs, git state races, duplicate dispatches and one false conflict.],
) <fig-fail>

== Integration with TinyAgent and pi

@tab-int compares Prism on its own with Prism inside the two runtimes. A full pass requires every check of the scenario. In these runs the coding agent writes its own edits, so we also report an outcome pass. An outcome pass requires only the checks that do not depend on a coordinator, namely preservation, no redundant calls and an attempted operation, with no unfinished step. TinyAgent with Prism passes 14 of 24 scenarios and pi with Prism passes 13, close to the 15 of Prism on its own. Detection stays at 18 of 24 in all three settings, since the coordinator decides it and not the agent.

#figure(
  table(
    columns: (auto, auto, auto, auto),
    align: (left, center, center, center),
    toprule,
    [Metric], [Scripted Prism], [TinyAgent with Prism], [pi with Prism],
    midrule,
    [Full pass], [15/24], [14/24], [13/24],
    [Outcome pass], [19/24], [18/24], [17/24],
    [Detection], [18/24], [18/24], [18/24],
    [Preservation], [21/24], [20/24], [19/24],
    [Runs with unfinished steps], [0], [2], [3],
    [Model calls], [49], [132], [145],
    [Tokens], [89,968], [258,345], [300,256],
    [Tokens per pass], [5,998], [18,453], [23,097],
    toprule,
  ),
  caption: [Scripted Prism and Prism under two agent runtimes, Qwen3 Coder 30B, 24 scenarios, one run each.],
) <tab-int>

@tab-int-scen in the appendix lists the outcome of every scenario. Both runtimes fail on Codex \#36719, in which Prism detects the overlap and notifies the session in time but the coding agent's own edits leave unexpected content in `session.py` and `ui.py`. pi also fails on OpenCode \#31248, where three scheduled edits are never accepted and the run ends unfinished. The cost of a live agent loop is clear. TinyAgent and pi make about three times as many model calls as Prism on its own and spend about three to four times as many tokens per passed scenario, because the coding agent now writes every edit and not only the repairs. We have not yet run the two runtimes without Prism, so these results show that Prism works inside real agents but do not yet measure its gain over no coordinator.

= Discussion

The results suggest that the two baselines fail for different reasons and that Prism addresses both. STORM checks every write, but it cannot see changes made outside its own agents, so it accepts writes that are based on old content. CAID keeps sessions apart, but it finds conflicts only when the work is merged, and some of them are never reported. Prism keeps the isolation of CAID and the write checks of STORM, and it also watches the shared repository for outside changes. This addition explains most of its gain in detection.

Early warnings of PRISM also make recovery easier. Of the 18 scenarios in which Prism ran a repair, 14 end in a pass, compared with 4 of 12 for CAID, as Prism revises a single file against its current version instead of resolving a merge conflict after the fact.

= Limitations

Our study has several limitations. First, Prism cannot block an edit made outside the agent sessions that it manages, such as a change by the user. It can only notice the edit after it happens and stop its own sessions from overwriting it. Second, early notices can raise false conflicts and trigger needless recovery. Third, recovery quality depends on the model, and a weak repair that keeps only one side of a change still loses an edit. Fourth, we have no ablation yet, so the gain of each mechanism on its own is unmeasured. Fifth, every result comes from one model and the integration runs have no fixed seed, so small differences between settings may not be stable. 

= Future Work

The most direct next step is an ablation study that turns off one mechanism at a time, to measure how much isolation, sync and notification, validation and recovery each contribute. Beyond evaluation, we plan tool adapters for more coding agents such as OpenCode and Claude Code, and cross tool scenarios in which sessions from different agents share one Prism coordinator.

= Conclusion

Parallel coding agent sessions lose each other's work in ways that real users report across six popular tools. We turned 24 such reports into a replayable benchmark and showed that two established designs, worktree isolation and shared workspace validation, leave most of these failures open, mainly by missing edits made outside their own agents. Prism addresses this gap and combines worktree isolation, digest based sync and overlap notification, freshness validation, LLM recovery and merge free integration in one coordinator. On the controlled evaluation it passes 15 of 24 scenarios against 6 for STORM and 4 for CAID, detects 18 conflicts in time, uses the fewest tokens per passed scenario and never fails a scenario that a baseline passes. Prism also works when integrated with real coding agents such as TinyAgent and pi.

#heading(numbering: none)[Contributions of Team Members]
// back matter keeps its figures in reading order, only the body floats
#set figure(placement: none)

@tab-roles lists the contributions of each team member.

#figure(
  table(
    columns: (auto, 1fr),
    align: (left, left),
    toprule,
    [Member], [Contribution],
    midrule,
    [Hasan Masum], [Problem formulation and architecture design, scenario schema and validator, Prism implementation, TinyAgent and pi integration and testing, diagrams and analysis],
    [Mehreen Rashid], [Issue mining and verification, scenario curation, CAID and STORM baseline implementation and testing],
    [Both], [Reproducing the 24 reports in their source tools, literature review, presentation slides and talk, midterm and final reports],
    toprule,
  ),
  caption: [Contributions of team members.],
) <tab-roles>

#counter(heading).update(0)
#set heading(numbering: "A.1")

#bibliography("refs.bib", style: "ieee", title: "References")

= Additional results

@tab-full lists further metrics of the controlled evaluation. Notification recall is the share of required recipients that were notified, averaged over the scenarios that name one. The false conflict and redundant call rows count the scenarios in which that criterion holds.

#figure(
  table(
    columns: (auto, auto, auto, auto),
    align: (left, center, center, center),
    toprule,
    [Metric], [CAID], [STORM], [Prism],
    midrule,
    [Detections missed or late], [11], [13], [3],
    [Mean detection lead (steps)], [#sym.minus;0.27], [0.00], [1.17],
    [Mean edits before detection], [2.00], [1.00], [0.63],
    [Notification recall], [0.75], [0.50], [1.00],
    [No false conflict], [0/1], [1/1], [0/1],
    [No redundant call], [0/2], [0/2], [0/2],
    [Rejected writes (conflicts)], [12], [9], [22],
    [LLM calls], [36], [23], [49],
    [Total tokens], [58,305], [50,062], [89,968],
    [Repair completion], [1.00], [1.00], [1.00],
    toprule,
  ),
  caption: [Further metrics of the controlled evaluation, 24 scenarios, one run each.],
) <tab-full>

// both charts list the scenarios in rows, so they share one row at equal height
#figure(
  grid(
    columns: 2,
    column-gutter: 0.15in,
    row-gutter: 5pt,
    svg("/analysis/output/2_detection_lead.svg", 3.05in),
    svg("/analysis/output/7_per_scenario.svg", 2.28in),
    [(a) Detection lead],
    [(b) Result per scenario],
  ),
  caption: [Per scenario results. (a) Detection lead, the number of steps by which detection comes before the step the scenario requires. Grey cells mark a missed or late detection. (b) Pass or fail result of every scenario under each approach.],
) <fig-lead>

@fig-lead to @fig-recovery give the remaining charts of the analysis, namely the detection lead and the pass or fail result of every scenario, the share of scenarios meeting each criterion, the token use and the repair outcomes.

#figure(
  svg("/analysis/output/4_criteria.svg", 90%),
  caption: [Share of applicable scenarios meeting each scoring criterion.],
) <fig-criteria>

#figure(
  svg("/analysis/output/5_cost.svg", 80%),
  caption: [Total tokens per approach, split into input and output, and tokens per passed scenario.],
) <fig-cost>

#figure(
  svg("/analysis/output/6_recovery.svg", 80%),
  caption: [Repair completion and repair success per approach.],
) <fig-recovery>

@tab-int-scen gives the outcome of every scenario under scripted Prism and under the two runtimes, using the outcome checks of @tab-int.

#figure(
  table(
    columns: (auto, auto, auto, auto),
    align: (left, center, center, center),
    toprule,
    [Scenario], [Scripted Prism], [TinyAgent with Prism], [pi with Prism],
    midrule,
    [Claude Code \#104352], [pass], [pass], [pass],
    [Claude Code \#43138], [pass], [pass], [pass],
    [Claude Code \#79354], [fail], [fail], [fail],
    [Claude Code \#90943], [pass], [pass], [pass],
    [Claude Code \#94794], [pass], [pass], [pass],
    [Claude Code \#97795], [pass], [pass], [pass],
    [Cline \#5292], [pass], [pass], [pass],
    [Cline \#7166], [fail], [fail], [fail],
    [Codex \#13554], [pass], [pass], [pass],
    [Codex \#36719], [pass], [fail], [fail],
    [Codex \#37226], [pass], [pass], [pass],
    [Codex \#38541], [pass], [pass], [pass],
    [Codex \#55884], [fail], [fail], [fail],
    [Codex \#5807], [pass], [pass], [pass],
    [Gemini CLI \#22945], [pass], [pass], [pass],
    [Gemini CLI \#26643], [fail], [fail], [fail],
    [Gemini CLI \#29078], [pass], [pass], [pass],
    [OpenCode \#30765], [pass], [pass], [pass],
    [OpenCode \#31248], [pass], [pass], [fail],
    [OpenCode \#31776], [pass], [pass], [pass],
    [OpenCode \#54026], [pass], [pass], [pass],
    [OpenCode \#60509], [fail], [fail], [fail],
    [Pi \#2327], [pass], [pass], [pass],
    [Pi \#9389], [pass], [pass], [pass],
    toprule,
  ),
  caption: [Outcome pass per scenario (preservation, no redundant call, attempted operation, no unfinished step).],
) <tab-int-scen>

= Additional case diagrams

The following diagrams show more scenarios from the benchmark, first as reported without protection and then under Prism.

#figure(
  svg("/docs/diagram/scenario/claude-code-97795.svg", 62%),
  caption: [Claude Code issue 97795 without protection.],
)

#figure(
  svg("/docs/diagram/scenario/gemini-cli-22945.svg", 62%),
  caption: [Gemini CLI issue 22945 without protection.],
)

#figure(
  svg("/docs/diagram/prism/prism-pi-2327.svg", 100%),
  caption: [Pi issue 2327 under Prism.],
)

#figure(
  svg("/docs/diagram/prism/prism-gemini-cli-22945.svg", 100%),
  caption: [Gemini CLI issue 22945 under Prism.],
)

#figure(
  svg("/docs/diagram/prism/prism-codex-37226.svg", 100%),
  caption: [Codex issue 37226 under Prism.],
)
