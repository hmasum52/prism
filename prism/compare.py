"""Compare CAID, STORM and Prism from model folders or saved batch exports."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared.trace_data import load_runs

ORDER = ("caid", "storm", "prism")


def load(directory):
    """Returns (scenario, approach) to the result row, with the wall time of that scenario run added."""
    rows = {}
    for run in load_runs([directory]):
        row = run.row
        if row["baseline"] in ORDER:
            rows[row["scenario"], row["baseline"]] = {**row, "wall": run.events[0][1]["duration_s"]}
    if not rows:
        raise ValueError(f"No comparison runs found in {directory}")
    return rows


def total_tokens(r):
    return r["tokens"]["input"] + r["tokens"]["output"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dirs", nargs="+", type=Path)
    rows = {}
    for d in parser.parse_args().dirs:
        rows.update(load(d))
    approaches = [a for a in ORDER if any(k[1] == a for k in rows)]
    scenarios = sorted({k[0] for k in rows})
    head = f"  {'approach':<8} {'oracle':<6} {'detect':>6}  {'notified':<18} {'llm calls':>9} {'tokens':>8} {'wall s':>7}"
    for sc in scenarios:
        mine = [rows[sc, a] for a in approaches if (sc, a) in rows]
        print(f"\n{sc}  ({', '.join(mine[0]['category'])})\n{head}")
        for r in mine:
            print(f"  {r['baseline']:<8} {r['status'].upper():<6} {str(r['detected']):>6}  {','.join(r['notified']) or '-':<18} {r['llm_calls']:>9} {total_tokens(r):>8} {r['wall'] if r['wall'] is not None else '-':>7}")
    common = [sc for sc in scenarios if all((sc, a) in rows for a in approaches)]
    print(f"\nSummary over the {len(common)} scenarios that every approach ran\n  {'approach':<8} {'passed':>7} {'tokens':>8} {'llm calls':>9} {'wall s':>7}")
    for a in approaches:
        mine = [rows[sc, a] for sc in common]
        wall = [r["wall"] for r in mine if r["wall"] is not None]
        print(f"  {a:<8} {sum(r['pass'] for r in mine):>3}/{len(mine):<3} {sum(total_tokens(r) for r in mine):>8} {sum(r['llm_calls'] for r in mine):>9} {round(sum(wall), 2) if wall else '-':>7}")


if __name__ == "__main__":
    main()
