"""One summary table of the three headline metrics for a slide or a short paper. Usage, from the repo root,
uv run python analysis/summary_table.py baseline/runs/qwen3-coder-30b prism/runs/qwen3-coder-30b
It prints the table as markdown and saves summary_table.md, summary_table.csv and summary_table.svg.
The best value of each row is bold in the markdown and shaded in the picture. The metrics come from analysis/analyze.py."""
import argparse
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from analyze import COLORS, HIGHER_IS_BETTER, NAMES, ROOT, best, build, headline, markdown, notes


def draw(df, approaches, out):
    cols = headline(df)
    metrics = list(HIGHER_IS_BETTER)
    fig = plt.figure(figsize=(9, 3.9))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.axis("off")
    table = ax.table(cellText=[[m] + [cols[a][m][0] for a in approaches] for m in metrics], colLabels=["Metric"] + [NAMES[a] for a in approaches],
                     colColours=["#555555"] + [COLORS[a] for a in approaches], cellLoc="center", colWidths=[0.28] + [0.24] * len(approaches), bbox=[0.02, 0.25, 0.96, 0.73])
    table.auto_set_font_size(False)
    table.set_fontsize(11)
    for (r, c), cell in table.get_celld().items():
        cell.set_edgecolor("#d0d0d0")
        if r == 0:
            cell.set_text_props(color="white", fontweight="bold")
        elif c == 0:
            cell.set_text_props(fontweight="bold")
        elif approaches[c - 1] in best(cols, metrics[r - 1]):
            cell.set_facecolor("#d9ead3")
            cell.set_text_props(fontweight="bold")
    fig.text(0.02, 0.01, "Shaded cells hold the best value of a row.\n" + "\n".join(notes(df, approaches)), fontsize=7.5, ha="left", va="bottom", color="#444444")
    fig.savefig(out / "summary_table.svg")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dirs", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "analysis" / "output")
    args = parser.parse_args()
    df, approaches = build(args.dirs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    cols = headline(df)
    pd.DataFrame({NAMES[a]: {m: cols[a][m][0] for m in HIGHER_IS_BETTER} for a in approaches}).rename_axis("Metric").to_csv(args.output_dir / "summary_table.csv")
    text = markdown(df, approaches)
    (args.output_dir / "summary_table.md").write_text(text + "\n", encoding="utf-8")
    draw(df, approaches, args.output_dir)
    print(text)
    print(f"\nsaved summary_table in md, csv and svg in {args.output_dir}")


if __name__ == "__main__":
    main()
