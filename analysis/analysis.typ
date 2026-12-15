#set document(title: "Evaluation Metrics and Results for CAID, STORM and Prism")
#set page(paper: "us-letter", margin: (x: 0.9in, y: 0.85in), numbering: "1")
#set text(size: 11pt)
#set par(justify: true)
#set heading(numbering: "1.")
#show heading: set block(above: 1.2em, below: 0.7em)
#show figure.where(kind: table): set figure.caption(position: top)
#show table: set text(size: 8.5pt)
#set table(stroke: none, inset: (x: 4pt, y: 3pt))
#show table.cell.where(y: 0): strong

#let toprule = table.hline(stroke: 0.8pt)
#let midrule = table.hline(stroke: 0.4pt)

#align(center)[
  #text(size: 16pt, weight: "bold")[Evaluation Metrics and Results for CAID, STORM and Prism]\
  #text(size: 12pt)[Analysis report for the concurrency control benchmark]
]

= Purpose and setup

This report presents the results of Prism and compares them with the two baselines, CAID and STORM. We judge the approaches with five headline metrics. The report defines them, shows the comparison and explains the failures that remain. Further metrics that we measured but do not rely on are collected in the appendix. All numbers come from `analysis/analyze.py`, and the summary table also comes from `analysis/summary_table.py`.

The benchmark has 24 scenarios built from issue reports for six coding tools. Each scenario specifies a timeline of reads, writes and other operations. All three approaches use the same fixtures and replay rules. In `codex-36719`, a timely overlap notice changes the UI agent's next operation. The model is called only to recover from a rejected write or a merge conflict.

The results contain one scored run per approach and scenario with the configured model `qwen3-coder:30b`, temperature 0 and seed 1234. After revising `codex-36719`, we reran that scenario for all three approaches and replaced its three rows in the saved results. The other 23 scenarios use their original runs. The results are in `baseline/runs/qwen3-coder-30b/history/full-force` for CAID and STORM and in `prism/runs/qwen3-coder-30b/history/full-force` for Prism.

= What pass and fail mean <sec-pass>

A scenario passes when every check that its fixture defines holds, and it fails when any one check fails. There is no partial credit. The checks come from the scenario file. The final files must equal the expected result, which keeps the work of both sides. The conflict must be detected by a deadline step. The right sessions must be notified. A few scenarios also limit overhead, for example no false conflict or no duplicate call. Finally, every scheduled operation must have been attempted.

Take `claude-code-104352` as an example. Session A reads `config.py` with `DEBUG=0` and `PORT=80`. Session B then writes `DEBUG=1`. Session A then writes `PORT=8080` based on its old read. The expected final file keeps both changes, so it holds `DEBUG=1` and `PORT=8080`. Detection is due by step 3 and A must be notified. Prism passes this scenario. B's write at step 2 tells A that its read is stale, A's write at step 3 is rejected, and the recovery agent rewrites it on top of B's change. The final file is correct, detection happened at step 2 and A was notified, so every check holds.

A scenario can fail even when detection is early. In `opencode-60509` Prism detected the conflict at step 2, but the model replaced one side of the change in its repair, so the final content check failed. In `claude-code-90943` the final files were correct, but Prism missed the detection requirement. All 72 approach and scenario pairs completed without a harness error.

= The five headline metrics <sec-metrics>

Rates are computed over the scenarios where the check applies, so the denominator is shown next to every rate.

*Pass rate.* The share of scenarios that pass, $ "pass rate" = "passed scenarios" / "all scenarios". $ It is the headline number and answers whether the approach works. Each scenario belongs to one or more categories from the issue analysis. Stale scenarios involve a write based on an outdated read, delayed scenarios involve a conflict that is found too late or a redundant dispatch, and merge scenarios involve integrating parallel work. A scenario with two categories counts in both.

*Preservation.* The share of scenarios whose final files satisfy their content checks. All 24 scenarios now have such a check. Reporting preservation alongside overall pass rate shows when an approach keeps the required changes but misses another requirement such as detection.

*Detection.* The share of the 21 scenarios that require detection where the conflict was seen by its deadline step. This tests the claim that early notification helps. We add one supporting number, the detection lead, $ "lead" = "deadline step" - "detect step". $ A positive lead means early, zero means exactly on the deadline and a negative lead means late. The mean lead is taken over scenarios where something was detected.

*Tokens per pass.* Total input and output tokens of all model calls divided by the number of passed scenarios. We use it for cost because it charges the spending to the outcome that it bought. Total tokens alone would favor an approach that never notices a conflict, since it never starts a repair and spends nothing.

*Repair success.* The share of scenarios that pass among those with at least one repair attempt. An attempt starts when an approach asks the engineer agent to fix a rejected write or merge conflict. The score still includes all scenario checks, and each approach can attempt repair on a different set of scenarios.

= Comparison results

@tab-summary shows the five metrics. Prism is best in every row.

#figure(
  table(
    columns: (1fr, auto, auto, auto),
    align: (left, right, right, right),
    toprule,
    [Metric], [CAID], [STORM], [Prism],
    midrule,
    [Pass rate], [3/24 (13%)], [6/24 (25%)], [*15/24 (63%)*],
    [Preservation], [9/24 (38%)], [8/24 (33%)], [*21/24 (88%)*],
    [Detection], [10/21 (48%)], [8/21 (38%)], [*18/21 (86%)*],
    [Tokens per pass], [19,300], [8,719], [*5,973*],
    [Repair success], [3/12 (25%)], [6/8 (75%)], [*14/18 (78%)*],
    toprule,
  ),
  caption: [The five headline metrics over the 24 scenarios, with the best value of each row in bold. The mean detection lead is -0.27 steps for CAID, 0.00 for STORM and 1.17 for Prism.],
) <tab-summary>

== Pass rate

Prism passes 15 of 24 scenarios, STORM passes 6 and CAID passes 3. @fig-pass shows the split by category. Prism passes 13 of 19 stale scenarios against 6 for STORM and 3 for CAID. In the merge category Prism passes 2 of 3, STORM 1 and CAID none. The delayed category is hard for all three. It contains the two duplicate dispatch scenarios, which need a mechanism that none of the approaches has, and the false conflict scenario `codex-13554`. Prism passes one of the four, the declared intent scenario `codex-36719`.

#figure(
  image("output/1_pass_rate.svg", width: 82%),
  caption: [Pass rate overall and by category, with passed over total above each bar.],
) <fig-pass>

@tab-versus compares Prism with each baseline scenario by scenario. Prism never fails a scenario that either baseline passes. It wins 12 scenarios against CAID and 9 against STORM, and the rest are ties. Eight of its wins come from scenarios that neither baseline passes. Six of them are scenarios where an outside editor changes a file that a session read, namely `claude-code-94794`, `cline-5292`, `codex-5807`, `opencode-30765`, `opencode-31248` and `opencode-31776`. The other two are the declared intent scenario `codex-36719` and the merge scenario `claude-code-97795`. The baselines cannot see an outside edit in time, so they fail the first six.

#figure(
  table(
    columns: (auto, auto, auto, auto, auto),
    align: (left, right, right, right, right),
    toprule,
    [Comparison], [Prism only passes], [Both pass], [Both fail], [Baseline only passes],
    midrule,
    [Prism and CAID], [12], [3], [9], [0],
    [Prism and STORM], [9], [6], [9], [0],
    toprule,
  ),
  caption: [Win, tie and loss counts from the per scenario pass results.],
) <tab-versus>

== Preservation and detection

Prism preserves the required content in 21 of 24 scenarios, compared with 8 for STORM and 9 for CAID. It detects the conflict on time in 18 of 21 scenarios, compared with 8 for STORM and 10 for CAID. Prism detects at least one step before the deadline in 17 of those 18 cases. It misses the deadline in `claude-code-90943`, `codex-38541` and `opencode-54026`, which both baselines also miss. @fig-lead shows the lead for every scenario.

In the revised `codex-36719`, both agents initially declare an edit to the session interface. Prism notifies both at step 2, so the UI agent revises its scope before the first write and uses the API agent's interface. The final files contain both changes and Prism makes no model calls. CAID detects the overlap at step 5 and makes three recovery calls. STORM emits no notice. Neither baseline preserves both changes in this scenario.

#figure(
  image("output/2_detection_lead.svg", width: 54%),
  caption: [Detection lead per scenario in steps before the deadline. Grey cells mean no detection or a late one.],
) <fig-lead>

== Cost

Prism uses 89,589 tokens in total, compared with 57,899 for CAID and 52,312 for STORM. It attempts repair in 18 scenarios, compared with 12 for CAID and 8 for STORM. Prism has the lowest aggregate cost per pass at 5,973 tokens, followed by STORM at 8,719 and CAID at 19,300. Costs vary by scenario. For example, Prism spends 4,857 tokens in `pi-9389`, compared with 4,817 for CAID. Its most expensive scenario is `opencode-31248`, where four stale writes lead to eight model calls and 22,628 tokens.

== Repair success

Among scenarios with a repair attempt, CAID passes 3 of 12, STORM passes 6 of 8 and Prism passes 14 of 18. Prism's pass on `codex-36719` contributes to the overall pass rate and falls outside this repair metric because the agents revise scope before either writes. The repair subsets differ by approach, so the rates describe outcomes for the cases each approach attempted.

== Where Prism still fails

@fig-causes assigns one primary failure category to each scenario. It classifies 10 CAID failures and 13 STORM failures as missed detection. CAID misses 11 deadlines in total, including `codex-36719`, which the chart classifies as a bad repair because recovery also fails to preserve the required content. Prism has three missed detections, three bad repairs, two duplicate dispatches and one false conflict.

#figure(
  image("output/3_failure_causes.svg", width: 82%),
  caption: [Outcome and main failure cause per approach.],
) <fig-causes>

The nine Prism failures fall into four groups.
- Bad repair. In `claude-code-79354`, `codex-55884` and `opencode-60509` the recovery edit kept only one side of the change. In `codex-55884` the coordinator accepted a recovery edit that restored the old file and overwrote the external change. Both baselines also fail all three scenarios.
- Not detected. In `claude-code-90943` the race is on the shared git index, in `codex-38541` a checkout discards work in a shared workspace, and in `opencode-54026` a whole worktree revert removes files. No file overlap is visible in any of them, so Prism has nothing to detect. Worktree isolation does keep the committed files correct in the last two.
- Duplicate dispatch. `cline-7166` and `gemini-cli-26643` need a mechanism that suppresses a repeated call. Prism does not provide one and neither do the baselines.
- False conflict. In `codex-13554` the final file is correct and preservation passes, but Prism rejected one write and flagged one conflict where the fixture allows none. STORM passes this criterion only because it never noticed the conflict and so lost one side of the change.

= Limits of this comparison

Every figure in this report comes from one run per scenario with one model at temperature 0, so there are no confidence intervals. The 24 scenarios are small in number, they are reconstructed from issue reports and their oracles were written by the project authors. Differences of one scenario should not be read as strong evidence, while the gap between 15 passes and 3 or 6 passes is large.

Three of Prism's nine failures followed recovery edits that the coordinator accepted and the preservation oracle rejected. The outcome depends on the model's proposed repair and on what the coordinator allows it to publish. The replay is serial and scripted. The reported wall times describe these runs, and estimating the token savings from early detection would require a paired experiment.

Prism sees changes made outside any session by comparing file digests after every step, which the source designs of CAID and STORM do not do. This is a design difference and not a bug in the comparison, but it explains much of the gain on the outside edit scenarios. An ablation that turns off one mechanism at a time would show how much each mechanism contributes. The engine has no switches for that yet, so it remains future work. Sessions of different tools are also not covered in this first version.

= Reproducing the numbers

To regenerate the numbers and charts from the saved runs, use these PowerShell commands from the repository root.

```
$baselineRun = "baseline/runs/qwen3-coder-30b/history/full-force"
$prismRun = "prism/runs/qwen3-coder-30b/history/full-force"
uv run python analysis/analyze.py $baselineRun $prismRun
uv run python analysis/summary_table.py $baselineRun $prismRun
typst compile analysis/analysis.typ
```

The analysis script keeps every metric in four csv tables and draws seven charts in svg format in `analysis/output`. The summary table script writes the five metric table in md, csv and svg format, ready for a slide or a short paper. The report reads the svg files from that folder.

#pagebreak()
#counter(heading).update(0)
#set heading(numbering: "A.1")

= Additional metrics <sec-extra>

The metrics below were measured but are not used as headline results. Most of them rest on very few scenarios, they change with the number of conflicts that an approach detects, or they carry no information. They are kept here so that a reader can check them. The charts below show the same numbers. Prism meets both notification requirements and the early detection requirement, which neither baseline meets, and all three approaches attempt every scheduled operation.

#figure(
  table(
    columns: (auto, 1fr, auto, auto, auto),
    align: (left, left, right, right, right),
    toprule,
    [Metric], [Definition and reason it is not a headline], [CAID], [STORM], [Prism],
    midrule,
    [Notification recall], [Expected recipients that were told. Only 2 scenarios name recipients], [0.75], [0.50], [1.00],
    [Edits before detection], [Writes done before the first signal, over detected scenarios. Only one scenario sets a limit], [2.00], [1.00], [0.63],
    [Detections missed], [Scenarios with no detection or a late one. It repeats the detection rate], [11], [13], [3],
    [Total tokens], [Input plus output tokens. It favors an approach that misses conflicts], [57,899], [52,312], [89,589],
    [LLM calls], [Model calls, all during recovery], [36], [24], [49],
    [Wall time in seconds], [Sum of the scenario spans. The runs used different endpoints and times], [119], [63], [491],
    [Repair completion], [Repairs recorded as resolved over repairs started. Preservation is scored separately], [12/12], [9/9], [22/22],
    [Conflicts counted], [Rejected writes or merge conflicts], [12], [9], [22],
    [False conflict criterion], [Applies to one scenario, `codex-13554`], [0/1], [1/1], [0/1],
    [Redundant call criterion], [Applies to two scenarios, the duplicate dispatch ones], [0/2], [0/2], [0/2],
    toprule,
  ),
  caption: [Additional metrics over the 24 scenarios.],
) <tab-extra>

== Criteria

@fig-criteria breaks the pass rate into the seven checks that the scorer can apply. Four of them apply to very few scenarios, which is why the denominators are small. Prism and CAID fail the false conflict criterion while STORM passes it, and all three fail the redundant call criterion.

#figure(
  image("output/4_criteria.svg", width: 92%),
  caption: [Each oracle criterion as passed over applicable scenarios. Darker cells mean a higher rate.],
) <fig-criteria>

== Token split

@fig-cost shows the total tokens split by direction. Input tokens dominate for all approaches and make up between 93 and 96 percent of the tokens.

#figure(
  image("output/5_cost.svg", width: 92%),
  caption: [Total tokens split by direction and tokens per passed scenario.],
) <fig-cost>

== Repair completion and success

@fig-recovery shows that all three approaches record every repair as completed. The scenario pass rate after a repair attempt varies because completion only records that a repair was accepted.

#figure(
  image("output/6_recovery.svg", width: 80%),
  caption: [Repair completion and repair success per approach.],
) <fig-recovery>

== Result per scenario

@fig-scenarios shows the pass or fail result of each approach on each scenario. Prism passes all 7 scenarios that either baseline passes, and it adds 8 more.

#figure(
  image("output/7_per_scenario.svg", width: 48%),
  caption: [Pass or fail of each approach on each scenario.],
) <fig-scenarios>
