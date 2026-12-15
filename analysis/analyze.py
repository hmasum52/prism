"""Measure the evaluation metrics of CAID, STORM and Prism and draw them with Seaborn. Usage, from the repo root,
uv run python analysis/analyze.py baseline/runs/qwen3-coder-30b/history/full-force prism/runs/qwen3-coder-30b/history/full-force
Accepts model folders and batch exports. Tables are printed and saved as csv, charts are saved as svg.
Only the scenarios that every approach ran are measured, so the approaches share one denominator.
The printed table holds the three headline metrics, each over all scenarios. The csv files and the charts keep every metric."""
import argparse
import sys
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.trace_data import load_runs

ORDER = ["caid", "storm", "prism"]
COLORS = {"caid": "#4c78a8", "storm": "#f58518", "prism": "#54a24b"}
NAMES = {"caid": "CAID", "storm": "STORM", "prism": "Prism"}
HIGHER_IS_BETTER = {"Pass rate": True, "Detection": True, "Tokens per pass": False}
CRITERIA = ["preservation", "detection", "notification", "early_detection", "false_conflicts", "redundant_calls", "operation_attempted"]
CLASSES = ["pass", "not detected", "duplicate dispatch", "false conflict", "bad repair", "lost update without repair", "other"]


def load(directory):
    """Result rows of one run directory, each with the wall time of its scenario span."""
    rows = [{**run.row, "wall": run.events[0][1]["duration_s"]} for run in load_runs([directory])
            if run.row["baseline"] in ORDER]
    if not rows:
        raise ValueError(f"No benchmark runs found in {directory}")
    return rows


def failure_class(r, c):
    """The main reason a scenario failed, a rule of thumb over the failed criteria."""
    if r["pass"]:
        return "pass"
    if c.get("redundant_calls") is False:
        return "duplicate dispatch"
    if c.get("detection") is False and r["llm_calls"] == 0:
        return "not detected"
    if c.get("false_conflicts") is False:
        return "false conflict"
    if c.get("preservation") is False:
        return "bad repair" if r["repairs"] else "lost update without repair"
    return "not detected" if c.get("detection") is False else "other"


def frame(rows):
    out = []
    for r in rows:
        exp = yaml.safe_load((ROOT / "data" / "test" / f"{r['scenario']}.yaml").read_text(encoding="utf-8"))["expected"]
        c = r["criteria"]
        deadline = exp.get("detect_by_step") if exp["must_detect"] else None
        want = set(exp.get("notify", []))
        out.append({
            "scenario": r["scenario"], "approach": r["baseline"], "category": r["category"], "passed": r["pass"], "status": r["status"],
            **{k: c.get(k) for k in CRITERIA},
            "deadline": deadline, "detected": r["detected"],
            "lead": deadline - r["detected"] if deadline is not None and r["detected"] is not None else None,
            "missed": deadline is not None and (r["detected"] is None or r["detected"] > deadline),
            "recall": len(want & set(r["notified"])) / len(want) if want else None,
            "edits_before": r["edits_before_detection"] if r["detected"] is not None else None,
            "conflicts": r["conflicts"], "llm_calls": r["llm_calls"],
            "tokens_in": r["tokens"]["input"], "tokens_out": r["tokens"]["output"], "tokens": r["tokens"]["input"] + r["tokens"]["output"],
            "repairs": len(r["repairs"]), "repairs_resolved": sum(x["resolved"] for x in r["repairs"]),
            "wall": r["wall"], "failure": failure_class(r, c)})
    return pd.DataFrame(out)


def rate(s):
    """k/n and the rate of a column of True, False and missing values."""
    s = s.dropna()
    return (f"{int(s.sum())}/{len(s)}", s.mean() if len(s) else float("nan"))


def summary(df):
    rows = []
    for a, g in df.groupby("approach"):
        passed, repaired = g["passed"].sum(), g[g["repairs"] > 0]
        rows.append({
            "approach": a, "scenarios": len(g), "passed": int(passed), "pass_rate": passed / len(g),
            "preservation": rate(g["preservation"])[0], "detection": rate(g["detection"])[0], "notification_recall": g["recall"].mean(),
            "mean_detection_lead": g["lead"].mean(), "detections_missed": int(g["missed"].sum()), "mean_edits_before_detection": g["edits_before"].mean(),
            "false_conflict_criterion": rate(g["false_conflicts"])[0], "redundant_call_criterion": rate(g["redundant_calls"])[0], "conflicts_total": int(g["conflicts"].sum()),
            "tokens_total": int(g["tokens"].sum()), "tokens_per_pass": g["tokens"].sum() / passed if passed else float("nan"),
            "llm_calls": int(g["llm_calls"].sum()),
            "repair_completion": g["repairs_resolved"].sum() / g["repairs"].sum() if g["repairs"].sum() else float("nan"),
            "repair_success": repaired["passed"].mean() if len(repaired) else float("nan"), "wall_seconds": g["wall"].sum()})
    return pd.DataFrame(rows).set_index("approach").T.rename_axis("metric")


def by_category(df):
    long = df.explode("category")
    parts = [df.assign(category="all")[["approach", "category", "passed"]], long[["approach", "category", "passed"]]]
    t = pd.concat(parts).groupby(["category", "approach"])["passed"].agg(["sum", "count"]).reset_index()
    t["rate"] = t["sum"] / t["count"]
    t["label"] = t["sum"].astype(int).astype(str) + "/" + t["count"].astype(str)
    return t


def versus(df):
    p = df.pivot(index="scenario", columns="approach", values="passed")
    rows = []
    for other in [a for a in ORDER if a != "prism" and a in p]:
        if "prism" in p:
            rows.append({"comparison": f"prism vs {other}", "prism only passes": int((p["prism"] & ~p[other]).sum()), "both pass": int((p["prism"] & p[other]).sum()),
                         "both fail": int((~p["prism"] & ~p[other]).sum()), "baseline only passes": int((~p["prism"] & p[other]).sum())})
    return pd.DataFrame(rows)


def build(dirs):
    """The measurement frame of the scenarios that every approach ran, and the approaches in display order."""
    rows = {}
    for d in dirs:
        rows.update({(r["scenario"], r["baseline"]): r for r in load(d)})
    approaches = [a for a in ORDER if any(k[1] == a for k in rows)]
    common = {s for s in {k[0] for k in rows} if all((s, a) in rows for a in approaches)}
    df = frame([r for (s, a), r in rows.items() if s in common])
    df["approach"] = pd.Categorical(df["approach"], approaches, ordered=True)
    return df, approaches


def ratio(s):
    """Text and value of a column of True and False, for example 15/24 (62%)."""
    s = s.dropna()
    k, n = int(s.sum()), len(s)
    return (f"{k}/{n} ({int(k / n * 100 + 0.5)}%)", k / n) if n else ("none", float("nan"))


def headline(df):
    """The three metrics for a slide or a short paper, as a dict of approach to metric to (text, value). All share one base, every scenario."""
    out = {}
    for a, g in df.groupby("approach", observed=True):
        passed = g["passed"].sum()
        tokens = g["tokens"].sum() / passed if passed else float("nan")
        # a scenario with no conflict to detect counts as not detected, so detection shares the base of pass rate
        out[a] = {"Pass rate": ratio(g["passed"]), "Detection": ratio(g["detection"].fillna(False).astype(bool)),
                  "Tokens per pass": (f"{tokens:,.0f}", tokens)}
    return out


def best(cols, metric):
    """The approaches that hold the best value of a metric."""
    vals = {a: c[metric][1] for a, c in cols.items() if c[metric][1] == c[metric][1]}
    if not vals:
        return set()
    top = (max if HIGHER_IS_BETTER[metric] else min)(vals.values())
    return {a for a, v in vals.items() if v == top}


def notes(df, approaches):
    lead = df.groupby("approach", observed=True)["lead"].mean()
    return [f"{len(df) // len(approaches)} scenarios, one run each. Every rate is over all scenarios.",
            "Pass rate means every check of the scenario holds. Detection means a conflict was caught by its deadline step.",
            "Tokens per pass is total LLM tokens divided by passed scenarios, lower is better.",
            "Mean detection lead in steps, " + ", ".join(f"{NAMES[a]} {lead[a]:.2f}" for a in approaches) + "."]


def markdown(df, approaches):
    cols = headline(df)
    lines = ["| Metric | " + " | ".join(NAMES[a] for a in approaches) + " |", "|---|" + "---|" * len(approaches)]
    for m in HIGHER_IS_BETTER:
        win = best(cols, m)
        lines.append(f"| {m} | " + " | ".join(f"**{cols[a][m][0]}**" if a in win else cols[a][m][0] for a in approaches) + " |")
    return "\n".join(lines) + "\n\nBold marks the best value in a row.\n\n" + "\n".join(notes(df, approaches))


def save(fig, out, name):
    fig.tight_layout()
    fig.savefig(out / f"{name}.svg")
    plt.close(fig)


def charts(df, out, approaches):
    sns.set_theme(style="whitegrid", context="talk", font_scale=0.7)
    pal = {a: COLORS[a] for a in approaches}
    # pass rate overall and by category
    t = by_category(df)
    fig, ax = plt.subplots(figsize=(9, 5))
    sns.barplot(t, x="category", y="rate", hue="approach", hue_order=approaches, palette=pal, ax=ax)
    for cont, a in zip(ax.containers, approaches):
        ax.bar_label(cont, labels=t[t["approach"] == a].set_index("category").loc[[x.get_text() for x in ax.get_xticklabels()], "label"], fontsize=8)
    ax.set(ylim=(0, 1.1), ylabel="pass rate", xlabel="", title="Pass rate overall and by category")
    save(fig, out, "1_pass_rate")
    # detection lead per scenario, required detection step minus detect step
    d = df[df["deadline"].notna()]
    lead = d.pivot(index="scenario", columns="approach", values="lead")[approaches]
    miss = d.pivot(index="scenario", columns="approach", values="missed")[approaches]
    fig, ax = plt.subplots(figsize=(6, 0.34 * len(lead) + 1.5))
    sns.heatmap(lead.where(~miss), annot=True, fmt=".0f", cmap="RdYlGn", center=0, linewidths=1, linecolor="white", cbar_kws={"label": "steps before the required step"}, ax=ax)
    ax.grid(False)
    for i in range(len(miss)):
        for j in range(len(approaches)):
            if miss.iloc[i, j]:  # no detection or a late one, drawn as a grey cell
                ax.add_patch(plt.Rectangle((j, i), 1, 1, color="#d0d0d0", lw=0))
                ax.text(j + 0.5, i + 0.5, "miss", ha="center", va="center", fontsize=8)
    ax.set(title="Detection lead in steps (miss means none or late)", xlabel="", ylabel="")
    save(fig, out, "2_detection_lead")
    # failure attribution
    f = pd.crosstab(df["approach"], df["failure"]).reindex(index=approaches, columns=CLASSES, fill_value=0)
    fig, ax = plt.subplots(figsize=(9, 4.5))
    f.plot(kind="bar", stacked=True, ax=ax, color=sns.color_palette("Set2", len(CLASSES)), rot=0)
    ax.set(title="Outcome and failure cause per approach", xlabel="", ylabel="scenarios")
    ax.legend(title="outcome", bbox_to_anchor=(1.02, 1), loc="upper left")
    save(fig, out, "3_failure_causes")
    # appendix charts, criteria rates as a heatmap with k/n labels
    crit = {a: {k: rate(g[k]) for k in CRITERIA} for a, g in df.groupby("approach", observed=True)}
    val = pd.DataFrame({a: {k: v[1] for k, v in d.items()} for a, d in crit.items()})[approaches].T
    lab = pd.DataFrame({a: {k: v[0] for k, v in d.items()} for a, d in crit.items()})[approaches].T
    fig, ax = plt.subplots(figsize=(10, 3.2))
    sns.heatmap(val, annot=lab, fmt="", cmap="Greens", vmin=0, vmax=1, cbar_kws={"label": "rate"}, linewidths=1, ax=ax)
    ax.grid(False)
    ax.set(title="Oracle criteria, passed over applicable scenarios", xlabel="", ylabel="")
    plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
    save(fig, out, "4_criteria")
    # cost, total tokens by direction and tokens per passed scenario
    s = summary(df).T
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.5))
    tin, tout = df.groupby("approach", observed=True)["tokens_in"].sum()[approaches], df.groupby("approach", observed=True)["tokens_out"].sum()[approaches]
    a1.bar(approaches, tin, color=[COLORS[a] for a in approaches], label="input")
    a1.bar(approaches, tout, bottom=tin, color=[COLORS[a] for a in approaches], alpha=0.5, label="output")
    a1.set(title="Total tokens", ylabel="tokens", axisbelow=True)
    a1.legend(title="direction")
    sns.barplot(x=approaches, y=s.loc[approaches, "tokens_per_pass"].astype(float), palette=pal, hue=approaches, legend=False, ax=a2)
    a2.set(title="Tokens per passed scenario", ylabel="tokens")
    save(fig, out, "5_cost")
    # recovery quality
    q = s.loc[approaches, ["repair_completion", "repair_success"]].astype(float).reset_index().melt(id_vars="approach", var_name="variable")
    fig, ax = plt.subplots(figsize=(8, 4.5))
    sns.barplot(q, x="variable", y="value", hue="approach", hue_order=approaches, palette=pal, ax=ax)
    for cont in ax.containers:
        ax.bar_label(cont, fmt="%.2f", fontsize=8)
    ax.set(ylim=(0, 1.1), xlabel="", ylabel="rate", title="Recovery quality")
    ax.legend(title="approach", bbox_to_anchor=(1.02, 1), loc="upper left")
    save(fig, out, "6_recovery")
    # pass or fail per scenario
    p = df.pivot(index="scenario", columns="approach", values="passed")[approaches].astype(int)
    fig, ax = plt.subplots(figsize=(5, 0.34 * len(p) + 1.5))
    sns.heatmap(p, annot=p.map(lambda v: "pass" if v else "fail"), fmt="", cmap=sns.color_palette(["#e0e0e0", "#54a24b"], as_cmap=True), cbar=False, linewidths=1, ax=ax)
    ax.grid(False)
    ax.set(title="Result per scenario", xlabel="", ylabel="")
    save(fig, out, "7_per_scenario")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dirs", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "analysis" / "output")
    args = parser.parse_args()
    df, approaches = build(args.dirs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    tables = {"summary": summary(df).reset_index(), "by_category": by_category(df), "versus": versus(df), "per_scenario": df.drop(columns=["category"]).sort_values(["scenario", "approach"])}
    for name, t in tables.items():
        t.to_csv(args.output_dir / f"{name}.csv", index=False)
    print(markdown(df, approaches))
    charts(df, args.output_dir, approaches)
    print(f"\nsaved every metric as csv and the charts as svg in {args.output_dir}")


if __name__ == "__main__":
    main()
