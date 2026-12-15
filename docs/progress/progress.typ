#set document(
  title: "Concurrency Control for Coding Agents, Midterm Progress Report",
  author: ("Hasan Masum", "Mehreen Rashid"),
)
#set page(paper: "us-letter", margin: (x: 0.9in, y: 0.85in), numbering: "1")
#set text(size: 11pt)
#set par(justify: true)
#set heading(numbering: "1.")
#show heading: set block(above: 1.2em, below: 0.7em)
#show figure.where(kind: table): set figure.caption(position: top)
#show table: set text(size: 8.5pt)
#show bibliography: set text(size: 8.5pt)
#show bibliography: set block(spacing: 0.5em)
#set table(stroke: none, inset: (x: 4pt, y: 3pt))
#show table.cell.where(y: 0): strong
#show link: set text(fill: rgb("#1c5cab"))

#let toprule = table.hline(stroke: 0.8pt)
#let midrule = table.hline(stroke: 0.4pt)

// draw.io appends a fallback notice for viewers without foreignObject support. Drop it.
#let svg(path, width) = image(
  bytes(read(path).replace(regex("<switch><g requiredFeatures[^>]*/><a [^>]*>.*?</a></switch></svg>"), "</svg>")),
  format: "svg",
  width: width,
)

#align(center)[
  #text(size: 16pt, weight: "bold")[Concurrency Control for Coding Agents]\
  #text(size: 13pt)[Midterm Project Progress Report]\
  Hasan Masum, Mehreen Rashid 
]

= Significance of the Topic

Developers now run several coding agent sessions at once on one repository, and many mix products such as Claude Code and Codex in the same project. This speeds up work but also lets one session silently destroy the work of another. For example, users report a subagent reverting hours of work in Claude Code @cc43138 and two Codex sessions losing uncommitted changes in a shared worktree @codex38541. Beyond lost work, late discovery of conflicts wastes tokens, since overlapping agents are noticed only after both have edited @codex36719 and aborting an agentic transaction can cost up to 100.3K tokens @atcc. Prior studies find similar problems at the repository level. Merge conflicts occur in 41.7% of pull request pairs from different agents, compared with 19.8% for pairs from the same agent @aidevpop, and two agents working together perform about 30% worse than a single agent @cooperbench. Therefore, an effective concurrency control method for coding agents should preserve the correctness of the code and reduce wasted cost.

= Problem Statement and Background

We study several coding agent sessions that work on one repository at the same time. The sessions may come from a single tool or from several different tools. We argue that a concurrency control system must let these sessions progress in parallel. It must also prevent silent overwrites and detect overlapping edits as early as possible. Finally, it should keep the tokens and time spent on resolving conflicts low. The most common failure we found in practice is the stale write. For example,  @fig-motivation illustrates it with a real report from Claude Code (issue \#104352 @cc104352). Session A reads `config.py` at $t_1$ and then spends time on LLM inference. Meanwhile Session B writes a new version at $t_2$. At $t_3$ Session A writes a file built from the old read, and Session B's change disappears without any warning from the tool.

#figure(
  svg("/docs/diagram/stale-write.svg", 74%),
  caption: [A stale write between two sessions, following Claude Code issue \#104352 @cc104352. Session A's late write silently replaces Session B's change.],
) <fig-motivation>

Existing mitigations each cover one stage of this problem. Worktree isolation keeps sessions apart during editing but postpones detection to merge time @caid. Shared-workspace coordinators detect stale writes as they happen but give no isolation and no help in resolving the overlap @storm. Moreover, neither approach accounts for sessions from different tools (e.g., Claude Code and Codex), which each handle concurrency differently. Our work addresses this gap.

= Related Work

Failures reported in practice are mostly stale-state overwrites. In our review of 24 verified reports from six coding tools, we found that nineteen involve an agent writing back content that had been changed after its read, including lost parallel edits in Pi @pi2327 and Gemini CLI @gemini29078, a background task overwriting later edits @cc79354, and a patch applied after a permission prompt without a re-check @oc31776. The remaining reports describe late conflict discovery @codex36719 and false line-level merge conflicts that waste tokens @codex13554. None of the 24 reports involves sessions from different coding agents (e.g., a Claude Code session and a Codex session editing the same repository). We therefore plan to create test scenarios for this kind of bug ourselves and label them separately. These failures resemble classical concurrency anomalies, such as lost updates and stale reads, as argued in a recent position paper @position. Studies of popular multi-agent systems also report failure rates between 41% and 86.7% @mast.

To address these failures, existing mitigations fall into two families. The first family is isolation, which gives each agent its own worktree and merges the results afterwards. CAID follows this design and gains 25.6 points on PaperBench, but conflicts still surface only at merge time @caid. The second family is shared-workspace coordination, where all agents edit the same working directory and a coordinator detects conflicts as soon as they happen. STORM rejects a write when a file the agent has read has since changed, and it outperforms a worktree baseline by 18.7 points on Commit0-Lite @storm. CodeCRDT converges concurrent text edits without merge failures, yet 5 to 10% of its results still contain semantic conflicts @codecrdt. AgentRoom adds file claims over a shared CRDT filesystem @agentroom.

Beyond these two families, other work adds a control layer on top of either design. Claim Plane requires agents to declare their intended changes before any write, which raises pair success from 23.3% to 50.0%, but it serializes 96.7% of executions @claimplane. CoAgent notifies an affected agent so that it can repair its own plan, and it stays within 5% of serial correctness @coagent. Overall, each of these techniques addresses only one stage of the problem. In addition, most are evaluated in a harness controlled by their authors and report task success, but not the tokens wasted by late conflict detection. To the best of our knowledge, no prior work combines isolation, write-time validation, early notification and repair, and none targets sessions from different coding agents. Our work aims to fill this gap.

= Overall Objectives

Our project has three goals. First, we build a benchmark of real concurrency failures taken from the issue trackers of popular open source and proprietary coding agents. Second, we will measure two existing baselines on this benchmark, one based on worktree isolation and one based on a shared-workspace coordinator. Third, we design and will implement a combined approach that keeps the strengths of both baselines. We will then evaluate it on the same benchmark to show that it removes the failures that each baseline leaves open. We further aim to make the combined approach work for several sessions of one coding agent and for sessions of different coding agents, since each agent handles concurrency differently.

= Current Progress

== Data acquisition

We mined the public GitHub issue trackers of Claude Code @claudecode, Codex @codexcli, Gemini CLI @geminicli, OpenCode @opencode, Cline @cline and Pi @pi for reports in which concurrent sessions, subagents, parallel tool calls or external processes damage shared code, the working tree or git state. We read each candidate in full and kept it only if it describes a genuine concurrency failure, following the issue-mining method of the study "Characterizing Faults in Agentic AI" @faults. This process gave us 24 verified reports, of which 18 are bug reports and 6 are feature requests that describe a failure. @tab-tools shows the split by tool.

We then characterized the reports in three ways. First, by interleaving, we found that 18 reports are stale overwrites, 2 are late detection, 2 are merge overhead and 2 are redundant parallel calls. Second, following the framing of STORM @storm, we grouped each report into one of three categories, namely `delayed` for delayed conflict detection, `stale` for a stale read or stale dependency and `merge` for merge overhead. Nineteen reports are `stale`, four are `delayed` and three are `merge`, and two reports carry two labels. Third, by setting, we found that 17 reports involve several sessions or tool calls of one coding agent, 4 involve an external process and 3 involve a human user editing in parallel.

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
  caption: [Verified reports per tool (24 in total).],
) <tab-tools>

== Preprocessing into test scenarios

A report is only a written description, so we cannot replay it directly. We therefore converted each of the 24 reports into one YAML scenario, named after the tool and the issue number. A scenario describes a small synthetic repository, the actors, a timed list of steps and the result that a correct mechanism must produce. This allows us to judge every baseline and our approach on identical input.

We copied the metadata of each scenario directly from the report. We wrote the repository, the steps and the oracles ourselves from the report text, and we kept them as small as the report allows. When the report does not state a detail, we recorded it as a note on the step. Finally, we wrote a validator script that checks four things. Each report has a scenario, and the title, kind, category and interleaving match the source record. Ids are unique. Every step names a declared actor and a known operation. Every scenario has at least one oracle.

== Scenario format

@tab-fields explains each field of a scenario. @lst-example then shows the scenario for the case drawn in @fig-motivation, so each field can be read against the figure.

#figure(
  table(
    columns: (auto, 1fr),
    align: (left, left),
    toprule,
    [Field], [Meaning],
    midrule,
    [`id`], [Unique name of the scenario, equal to the tool and issue number.],
    [`source`], [Provenance of the report, namely tool, repository, issue number, link, title, opening date, open or closed state and kind (bug or feature).],
    [`category`], [Failure group, one or more of `delayed` (conflict found late, tokens wasted), `stale` (write based on an out-of-date read) and `merge` (merge overhead or false conflicts), as a list because a report can carry two.],
    [`interleaving`], [Pattern of the race, for example stale overwrite, late detection, merge overhead or redundant parallel call.],
    [`setting`], [Who collides, either sessions of one tool, an agent and a user, or an agent and an external process.],
    [`shared_resource`], [The state the actors contend for, such as a source file, the working tree or the git index.],
    [`actors`], [The participants, each with an id and a role such as session, subagent, user or background task.],
    [`repo`], [The starting repository, with file contents and git settings such as branch and whether worktrees are used.],
    [`steps`], [The ordered timeline. Each step has a time `t`, an `actor`, an operation (read, write, commit, revert, checkout, external edit, wait, land, call or declare), a path, optional content and `based_on`, the step whose read the write derives from.],
    [`expected`], [What a correct mechanism must achieve, namely whether the conflict must be detected, by which step, who must be notified and the expected final files.],
    [`oracle`], [Machine-checkable assertions such as no lost update, file equals, detected by a step, no redundant call or maximum edits before detection.],
    [`failure_baseline`], [One sentence stating what silently goes wrong without protection.],
    [`proposed_fix`], [The remedy suggested in the report thread, kept for reference and left empty when none was given.],
    toprule,
  ),
  caption: [Fields of a test scenario.],
) <tab-fields>

#figure(
  align(left, block(width: 100%, inset: 6pt, stroke: 0.4pt + luma(160), radius: 2pt, text(size: 7.5pt, raw(lang: "yaml", block: true,
"id: claude-code-104352
source:
  tool: Claude Code
  repo: anthropics/claude-code
  issue: 104352
  title: Shared cross-session edit log, so sessions and sub-agents notice files changed by others
  opened: '2026-10-22'
  state: open
  kind: feature
category: [stale]
interleaving: late-detection
setting: same-tool
shared_resource: files edited by several sessions
actors: [{id: A, role: session}, {id: B, role: session}]
repo:
  files: {config.py: \"DEBUG=0\\nPORT=80\\n\"}
  git: {branch: main, worktrees: false}
steps:
  - {t: 1, actor: A, op: read, path: config.py}
  - {t: 2, actor: B, op: write, path: config.py, content: \"DEBUG=1\\nPORT=80\\n\"}
  - {t: 3, actor: A, op: write, path: config.py, based_on: 1, content: \"DEBUG=0\\nPORT=8080\\n\"}
expected:
  must_detect: true
  detect_by_step: 3
  notify: [A]
  final_files: {config.py: \"DEBUG=1\\nPORT=8080\\n\"}
oracle:
  - {type: no_lost_update, path: config.py, contains: [\"DEBUG=1\", \"PORT=8080\"]}
  - {type: detected_by, step: 3}
failure_baseline: Each session only knows its own reads, so A never learns that B changed the file.
proposed_fix: Per-project edit log (sequence, session, path, sha256) with a pre-use check"
  )))),
  caption: [Scenario for Claude Code issue 104352.],
  kind: raw,
) <lst-example>

In this example, `steps` encodes the three events of @fig-motivation, where the write at $t=3$ declares `based_on: 1`, meaning it was derived from a read that is no longer current. The `expected` block states that a correct mechanism flags the conflict at step 3, notifies A and keeps both B's `DEBUG=1` and A's `PORT=8080`. The two `oracle` entries turn that expectation into checks that fail when B's change is lost, which is exactly the outcome of `failure_baseline`.

== Baselines

We selected one baseline from each family of the related work. The first is worktree-based isolation, as used in CAID @caid, where each session edits its own git worktree and the changes are merged into the main branch only after the tests pass. The second is a shared-workspace coordinator, as used in STORM @storm, where sessions edit one workspace and the coordinator rejects a write when a file that the session has read has since changed. We chose these two baselines because they represent opposite designs, report gains on the Commit0 benchmark @commit0, and are described in enough detail for us to rebuild them.

So far, we verified all 24 scenarios by reproducing each one in its source coding tool, and we ran smoke tests to check our baseline setup. We have not yet completed the full baseline runs over all 24 scenarios, and we plan to run them this week.

== Proposed combined approach

Our approach combines the strengths of both baselines and extends them across coding agents concurrent sessions. @fig-arch shows the high-level architecture. Sessions of different tools, here two Claude Code sessions and one Codex session, talk to a concurrency coordinator that sits outside any session, so it needs no change to the tools themselves. Inside the coordinator, worktree isolation gives each session its own checkout so edits cannot interleave. Freshness validation rejects a write when a file the session read has changed. Overlap notification tells the affected sessions which files changed as soon as a conflict becomes visible, instead of at merge time. Repair lets a session revise its own plan, rather than abort, after it has been told. A shared state store holds file versions, declared edit intent and an edit log, and it is the only thing the coordinator needs to know about the sessions, which is what lets it treat different tools in the same way. Validated writes flow into the shared repository, and the intended outcome is no silent overwrites, early overlap detection and fewer wasted tokens.

#figure(
  svg("/docs/diagram/architecture.svg", 88%),
  caption: [High-level architecture of the proposed combined approach.],
) <fig-arch>

The design is complete at this level and implementation is the next stage of the project.

== Results so far

The results we have obtained so far relate to the dataset and the experimental setup. We have built and validated 24 scenarios from six coding agents, and we reproduced each scenario in its source coding agent. We also ran smoke tests (i.e., quick initial runs on a few scenarios to check that the setup works end to end), which confirmed that our baseline setup works as intended. We also plan to extend the dataset with additional scenarios, including cross-agent and cross-file cases that no verified report covers.

= Timeline

@tab-time lists the remaining work.

#figure(
  table(
    columns: (auto, 1fr, auto),
    align: (left, left, left),
    toprule,
    [Dates], [Work], [Milestone],
    midrule,
    [Nov 10 to 16], [Full runs of both baselines on all 24 scenarios and scoring against the oracles], [Baseline results],
    [Nov 17 to 23], [Implement the combined approach (coordinator, freshness validation, notification, repair) and run it on the scenarios], [Prototype],
    [Nov 24 to 30], [Full three-way evaluation, and constructed cross-tool and cross-file scenarios], [Evaluation],
    [Dec 1 to 5], [Analysis, final report], [Final report],
    toprule,
  ),
  caption: [Plan for the remaining work.],
) <tab-time>

= Deliverables

Our deliverables are the extended dataset of test scenarios, the baseline harness with its results, the prototype of the combined approach, the final report, and the full codebase with detailed documentation.

= Contributions of Team Members

We both reproduced the reports in their source tools, and we write the report together. Otherwise, we split the work as mentioned in @tab-roles.

#figure(
  table(
    columns: (auto, 1fr, 1fr),
    align: (left, left, left),
    toprule,
    [Member], [Completed], [Remaining],
    midrule,
    [Hasan Masum], [Scenario schema and validator, baseline setup, architecture design, diagrams], [Full baseline runs, implementation of the combined approach, codebase and documentation],
    [Mehreen Rashid], [Issue mining and verification, scenario curation], [Constructed cross-agent and cross-file scenarios, scoring of runs against the oracles, analysis of results],
    [Both], [Reproducing the 24 reports in their source tools, midterm report], [Three-way evaluation, interpreting results, final report and release],
    toprule,
  ),
  caption: [Contributions],
) <tab-roles>

#bibliography("refs.bib", style: "ieee", title: "References")
