"""Validate data/test/*.yaml against docs/related/issues.csv. Usage: python scripts/validate_scenarios.py

Scenario schema: id, source{tool,repo,issue,url,title,opened,state,kind}, category[delayed|stale|merge],
interleaving, setting, shared_resource, actors[{id,role}], repo{files,git}, steps[{t,actor,op,...}],
expected{must_detect,...}, oracle[{type,...}], failure_baseline, proposed_fix.
Step fields: based_on = t of the read this write derives from (0 = initial repo state).
"""
import csv, sys
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent
OPS = {"read", "write", "commit", "revert", "checkout", "external_edit", "wait", "land", "call", "declare"}
ORACLES = {"no_lost_update", "file_equals", "detected_by", "no_false_conflict", "no_redundant_call", "max_edits_before_detection"}
CATS = {"delayed", "stale", "merge"}
CSV_CAT = {"S1": "delayed", "S2": "stale", "S3": "merge"}  # issues.csv still uses the S codes
SRC = ["tool", "repo", "issue", "url", "title", "opened", "state", "kind"]
TOP = ["id", "source", "category", "interleaving", "setting", "shared_resource", "actors", "repo", "steps",
       "expected", "oracle", "failure_baseline", "proposed_fix"]

errs = []
def bad(f, msg): errs.append(f"{f}: {msg}")

rows = list(csv.DictReader(open(ROOT / "docs/related/issues.csv", encoding="utf-8")))
want = {(r["repo"], int(r["issue"])): r for r in rows}
seen, ids = set(), set()
files = sorted((ROOT / "data/test").glob("*.yaml"))

for p in files:
    d = yaml.safe_load(p.read_text(encoding="utf-8"))
    n = p.name
    for k in TOP:
        if k not in d: bad(n, f"missing {k}")
    if errs and errs[-1].startswith(n) and "missing" in errs[-1]: continue
    if d["id"] != p.stem: bad(n, "id differs from filename")
    if d["id"] in ids: bad(n, "duplicate id")
    ids.add(d["id"])
    s = d["source"]
    for k in SRC:
        if k not in s: bad(n, f"source missing {k}")
    key = (s["repo"], s["issue"])
    r = want.get(key)
    if not r: bad(n, "issue not in issues.csv")
    else:
        seen.add(key)
        if r["title"] != s["title"]: bad(n, "title differs from csv")
        if r["interleaving"] != d["interleaving"]: bad(n, "interleaving differs from csv")
        if [CSV_CAT[x] for x in r["symptom"].split(";")] != d["category"]: bad(n, "category differs from csv")
        if r["kind"] != s["kind"]: bad(n, "kind differs from csv")
    if not set(d["category"]) <= CATS: bad(n, "bad category")
    actors = {a["id"] for a in d["actors"]}
    last, ts = 0, set()
    for st in d["steps"]:
        if st["t"] <= last: bad(n, f"step t={st['t']} not increasing")
        last = st["t"]; ts.add(st["t"])
        if st["actor"] not in actors: bad(n, f"step {st['t']} unknown actor")
        if st["op"] not in OPS: bad(n, f"step {st['t']} unknown op {st['op']}")
        b = st.get("based_on")
        if b is not None and b != 0 and b not in ts - {st["t"]}: bad(n, f"step {st['t']} based_on {b} not an earlier step")
        if st["op"] in {"write", "external_edit"} and "content" not in st: bad(n, f"step {st['t']} write without content")
    if not d["oracle"]: bad(n, "no oracle")
    for o in d["oracle"]:
        if o["type"] not in ORACLES: bad(n, f"unknown oracle {o['type']}")
        if o["type"] == "detected_by" and o["step"] not in ts: bad(n, "detected_by step missing")
        if o["type"] == "detected_by" and (not d["expected"]["must_detect"] or o["step"] != d["expected"].get("detect_by_step")):
            bad(n, "conflicting detection requirements")
        final = d["expected"].get("final_files", {})
        if o["type"] == "file_equals" and o.get("ref") != "HEAD" and o["path"] in final:
            if final[o["path"]] != o["content"] or d["expected"].get("alternate_final_files", {}).get(o["path"]):
                bad(n, "conflicting final file requirements")
        if o["type"] == "no_lost_update" and o["path"] in final:
            allowed = [final[o["path"]], *d["expected"].get("alternate_final_files", {}).get(o["path"], [])]
            if any(not all(part in content for part in o["contains"]) for content in allowed):
                bad(n, "final content conflicts with preservation requirement")
    if not set(d["expected"].get("notify", [])) <= actors: bad(n, "unknown notification recipient")
    if not set(d["expected"].get("alternate_final_files", {})) <= d["expected"].get("final_files", {}).keys():
        bad(n, "alternate content without a primary final file")
    if d["expected"].get("must_detect") and "detect_by_step" not in d["expected"]: bad(n, "must_detect without detect_by_step")

for k in want.keys() - seen: bad("csv", f"no scenario for {k}")
print(f"{len(files)} scenarios, {len(rows)} csv rows")
for e in errs: print("ERROR", e)
sys.exit(1 if errs else 0)
