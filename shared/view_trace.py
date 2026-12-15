"""Print terminal timelines for saved baseline, Prism, and TinyAgent runs."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shared.run_files import ROOT, RUN_ROOTS, run_directories
from shared.trace_data import event_label, load_runs


W = 36


def print_run(run, depth):
    _, top = run.events[0]
    origin, total = top["start_s"], top["duration_s"]
    row = run.row
    print(f"{row['scenario']} / {row['baseline']}  {run.model}  {row['status'].upper()}  {row['llm_calls']} LLM calls")
    for level, span in run.events:
        if level > depth:
            continue
        start = int((span["start_s"] - origin) / total * W) if total else 0
        size = max(1, round(span["duration_s"] / total * W)) if total else 1
        offset = min(max(start, 0), W - 1)
        bar = " " * offset + "#" * min(size, W - offset)
        mark = " ERROR" if span["status"] == "error" else ""
        print(f"{'  ' * level}{span['type']:<8} {span['name'][:38]:<38} "
              f"{span['duration_s']:>7.2f} s |{bar:<{W}}| {event_label(span)}{mark}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, action="append",
                        help="run, model, or runner directory. Repeat to inspect multiple sources")
    parser.add_argument("scenario", nargs="?", help="filter by scenario ID or approach")
    parser.add_argument("depth", nargs="?", type=int)
    args = parser.parse_args()
    depth = args.depth if args.depth is not None else (99 if args.scenario else 0)
    want = (args.scenario or "").casefold()
    directories = args.output_dir or RUN_ROOTS
    if want:
        fixture_ids = {path.stem for path in (ROOT / "data/test").glob("*.yaml")}
        if want in fixture_ids:
            directories = [
                folder
                for directory in directories
                for folder in run_directories(directory)
                if folder == directory or folder.name == want or folder.name not in fixture_ids
            ]
    matched = False

    def warn_unreadable(error):
        print(f"Could not read saved run. {error}", file=sys.stderr)

    for run in load_runs(directories, on_read_error=warn_unreadable):
        if want in f"{run.row['scenario']} / {run.row['baseline']}".casefold():
            print_run(run, depth)
            matched = True
    if not matched:
        parser.exit(1, "No matching saved runs\n")


if __name__ == "__main__":
    main()
