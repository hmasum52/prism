"""Simple tracer. Writes one JSON line per span to a trace file, where a span has a type, a name, a parent, a start time and a duration.
Span types are WORKFLOW (a run or one scenario under one approach), TASK (a timeline step or the scoring), AGENT (one engineer loop),
CHAT (one model call), TOOL (one file_editor call), COORD (a STORM or Prism coordinator decision), MERGE (a CAID merge),
NOTIFY (a Prism overlap notification) and INTEGRATE (a Prism write copied into main).
Lines are written when a span closes, so children come before their parent, and ids follow the order the spans opened."""
import json, time
from contextlib import contextmanager
from pathlib import Path


def timed(fn, *args, **kw):
    """Call fn and return (its result, seconds spent)."""
    t0 = time.perf_counter()
    out = fn(*args, **kw)
    return out, round(time.perf_counter() - t0, 3)


class Tracer:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text("", encoding="utf-8")  # one trace per run
        self.stack, self.n, self.t0 = [], 0, time.perf_counter()

    @contextmanager
    def span(self, kind, name, **attrs):
        """Open a span nested in the current one. The with target is the attrs dict, so the body can add results before the span closes."""
        self.n += 1
        rec = {"id": self.n, "parent": self.stack[-1] if self.stack else None, "type": kind, "name": name, "start_s": round(time.perf_counter() - self.t0, 3), "attrs": attrs}
        self.stack.append(self.n)
        t = time.perf_counter()
        rec["status"] = "ok"
        try:
            yield attrs
        except BaseException as e:
            rec["status"], rec["error"] = "error", type(e).__name__
            raise
        finally:
            self.stack.pop()
            rec["duration_s"] = round(time.perf_counter() - t, 3)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")


def tokens(calls):
    """Sum token counts over logged calls. Calls whose usage is unknown are counted apart so a total is never mistaken for complete."""
    known = [c for c in calls if c["input_tokens"] is not None]
    return {"input": sum(c["input_tokens"] for c in known), "output": sum(c["output_tokens"] for c in known), "unknown_calls": len(calls) - len(known)}
