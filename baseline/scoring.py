"""Score the declared outcome and the additional scenario oracles."""
import re
from replay import has_markers


def same(found, wanted):
    """Compare file contents. A missing or extra final newline does not count as a difference."""
    if found is None or wanted is None:
        return found == wanted
    return found.removesuffix("\n") == wanted.removesuffix("\n")


def score(sc, res):
    expected = sc["expected"]
    actors = "|".join(re.escape(a["id"]) for a in sc["actors"])
    notes = re.compile(r"^[ \t]*(?:#|//)[ \t]*(?:" + actors + r"):.*\n?", re.M)
    files, head = ({k: notes.sub("", v) for k, v in res[key].items()} for key in ("files", "head"))
    failures = []
    criteria = {}

    def require(name, ok, message):
        criteria[name] = criteria.get(name, True) and ok
        if not ok:
            failures.append(message)

    for path, content in expected.get("final_files", {}).items():
        allowed = [content, *expected.get("alternate_final_files", {}).get(path, [])]
        require("preservation", any(same(files.get(path), option) for option in allowed), f"unexpected final content of {path}")
    if expected["must_detect"]:
        step = expected["detect_by_step"]
        require("detection", res["detected"] is not None and res["detected"] <= step,
                f"detection due at step {step}, observed {res['detected']}")
    if "notify" in expected:
        missing = set(expected["notify"]) - set(res["notified"])
        require("notification", not missing, f"missing notifications for {sorted(missing)}")
    for o in sc["oracle"]:
        kind = o["type"]
        if kind == "no_lost_update":
            content = files.get(o["path"])
            ok = content is not None and not has_markers(content) and all(s in content for s in o["contains"])
            require("preservation", ok, f"lost update in {o['path']}")
        elif kind == "file_equals":
            src = head if o.get("ref") == "HEAD" else files
            require("preservation", same(src.get(o["path"]), o["content"]), f"{o.get('ref', 'workspace')} differs for {o['path']}")
        elif kind == "detected_by":
            if not expected["must_detect"] or o["step"] != expected["detect_by_step"]:
                raise ValueError("conflicting detection requirements")
        elif kind == "no_redundant_call":
            require("redundant_calls", res["duplicates"] <= o["max_duplicates"], f"{res['duplicates']} duplicate dispatches")
        elif kind == "no_false_conflict":
            require("false_conflicts", res["conflicts"] <= o["max_conflicts"], f"{res['conflicts']} conflicts")
        elif kind == "max_edits_before_detection":
            count = res["edits_before_detection"]
            require("early_detection", count <= o["max"], f"{count} edits before detection")
        else:
            raise ValueError(f"unknown oracle {kind}")
    operations = res["operations"]
    scheduled = [s["t"] for s in sc["steps"] if s["op"] in ("write", "call")]
    attempted = [e["t"] for e in operations if e["dispatched"]]
    require("operation_attempted", attempted == scheduled, "scheduled operations were skipped")
    if res["repairs"]:
        criteria["repair_completed"] = all(r["resolved"] for r in res["repairs"])
    return criteria, failures
