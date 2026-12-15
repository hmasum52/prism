"""Locate the latest saved live TinyAgent demo."""
import json


def latest_demo(root):
    candidates = []
    for summary in root.glob("*/results.json"):
        if (summary.parent.name.lower() in {"archive", "history"} or summary.parent.is_symlink()
                or summary.is_symlink() or not (summary.parent / "trace.jsonl").is_file()):
            continue
        try:
            data = json.loads(summary.read_text(encoding="utf-8"))
            modified = summary.stat().st_mtime_ns
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("mode") == "live" and data.get("scenario") == "config.py concurrent edits":
            candidates.append((modified, summary.parent))
    return max(candidates, default=(0, None))[1]
