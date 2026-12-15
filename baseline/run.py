"""Replay data/test scenarios under CAID and STORM and score them. Usage, from the repo root, uv run python baseline/run.py"""
import argparse, hashlib, json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))  # the engines import the shared package from the repo root

import yaml
import caid.engine as caid
import storm.engine as storm
from shared.tracer import Tracer, timed, tokens
from shared.run_files import check_model_folder, model_folder, run_destination
from scoring import score
from replay import is_edit

PARAMS = {"temperature": 0, "seed": 1234}


def load_env():
    p = ROOT / ".env"
    if not p.exists():
        sys.exit("Missing .env at the repo root. Create it with OPENAI_BASE_URL, OPENAI_API_KEY and MODEL.")
    env = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "MODEL"):
        if not env.get(k):
            sys.exit(f"{k} is not set in .env")
    return env


class LLM:
    """Shared client with an on disk cache. Each engineer conversation goes through chat(), and the prompts live in the engines like in the originals.
    mode is use (read and write the cache), off (never read or write it), force (always call the model and overwrite the entry)
    or only (read the cache and fail on a miss, so a run never spends)."""

    def __init__(self, env, output_dir, cache=None, mode="use"):
        self.env, self.client, self.calls, self.network, self.log = env, None, 0, 0, []
        self.tracer = Tracer(output_dir / "trace.jsonl")
        self.cache, self.mode = cache or HERE / "cache", mode
        if mode != "off":
            self.cache.mkdir(parents=True, exist_ok=True)

    def chat(self, msgs, tools, phase):
        """One model call. Returns the assistant message with its tool calls, if any."""
        self.calls += 1
        with self.tracer.span("CHAT", "llm", model=self.env["MODEL"], phase=phase, **PARAMS) as at:
            try:
                m, usage, key, hit, sec = self._chat(msgs, tools)
            except Exception:
                self.log.append({"phase": phase, "failed": True, "cache_hit": False, "live_latency_s": None,
                                 "input_tokens": None, "output_tokens": None})
                raise
            tok = {"input_tokens": usage.get("in"), "output_tokens": usage.get("out")}  # None when the server sent no usage
            # the cache flag and the model latency go to the trace only, so results.json stays identical between runs
            at.update(prompt_hash=key[:12], cache_hit=hit, model_latency_s=sec, **tok, messages=msgs, response=m)
        self.log.append({"response": m, "phase": phase, "cache_hit": hit,
                         "live_latency_s": None if hit else sec, **tok})
        return m

    def _chat(self, msgs, tools):
        env, params = self.env, PARAMS
        key = hashlib.sha256(json.dumps([env["MODEL"], msgs, tools, params], sort_keys=True).encode()).hexdigest()
        f = self.cache / f"{key}.json"
        if self.mode in ("use", "only") and f.exists():
            c = json.loads(f.read_text(encoding="utf-8"))
            return c["message"], c.get("usage", {}), key, True, c.get("latency_s")  # the stored model time, None for older entries
        if self.mode == "only":
            raise RuntimeError(f"no cached reply for prompt {key[:12]}")
        if self.client is None:
            from openai import OpenAI
            self.client = OpenAI(base_url=env["OPENAI_BASE_URL"], api_key=env["OPENAI_API_KEY"])
        try:
            self.network += 1
            r, sec = timed(self.client.chat.completions.create, model=env["MODEL"], messages=msgs, tools=tools, **params)
        except Exception as e:  # never surface the message, it could carry the endpoint
            raise RuntimeError(f"LLM call failed with {type(e).__name__}") from None
        got = r.choices[0].message
        m = {"role": "assistant", "content": got.content or ""}
        if got.tool_calls:
            # the server picks a random id and the id goes back into the next prompt, so a fixed id keeps live runs repeatable
            m["tool_calls"] = [{"id": f"call_{i}", "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                               for i, c in enumerate(got.tool_calls)]
        u = {"in": r.usage.prompt_tokens, "out": r.usage.completion_tokens} if r.usage else {}
        if self.mode != "off":
            f.write_text(json.dumps({"message": m, "usage": u, "latency_s": sec}), encoding="utf-8")
        return m, u, key, False, sec


def load(p, tasks):
    sc = yaml.safe_load(p.read_text(encoding="utf-8"))
    links = sc["repo"].pop("symlinks", {})  # real symlinks are unreliable on Windows, a leading link folder is rewritten to its target
    rp = lambda q: next((v + q[len(k):] for k, v in links.items() if q == k or q.startswith(k + "/")), q)
    paths = set()
    for st in sc["steps"]:
        for variant in (st, st.get("on_notice", {}).get("step", {})):
            paths.update(variant.get("paths", []))
            if "path" in variant:
                paths.add(variant["path"])
                variant["real"] = rp(variant["path"])
    sc["real"], sc["alias"] = {q: rp(q) for q in paths}, rp
    sc["tasks"] = {int(t): v for t, v in tasks.get(sc["id"], {}).items()}
    for st in sc["steps"]:
        if is_edit(st) and st["t"] not in sc["tasks"]:
            sys.exit(f"{sc['id']} step {st['t']} has no task in tasks.yaml")
    return sc


ENGINES = (("caid", caid), ("storm", storm))


def summarize(rows, names):
    summary = {}
    for name in names:
        mine = [r for r in rows if r["baseline"] == name]
        valid = [r for r in mine if r["status"] != "error"]
        counts = {"scenarios": len(mine), "errors": len(mine) - len(valid)}
        def fraction(group):
            return f"{sum(r['pass'] for r in group)}/{len(group)}"
        counts["overall"] = fraction(valid)
        for cat in ("delayed", "stale", "merge"):
            counts[cat] = fraction([r for r in valid if cat in r["category"]])
        counts["criteria"] = {}
        for key in sorted({k for r in valid for k in r["criteria"]}):
            values = [r["criteria"][key] for r in valid if key in r["criteria"]]
            counts["criteria"][key] = f"{sum(values)}/{len(values)}"
        calls = [call for r in mine for call in r["calls"]]
        counts.update(usage(calls))
        summary[name] = counts
    return summary


def usage(calls):
    live = [c["live_latency_s"] for c in calls if c["live_latency_s"] is not None]
    return {"tokens": tokens(calls),
            "phase_tokens": {p: tokens([c for c in calls if c["phase"] == p]) for p in ("initial", "repair")},
            "cache_hits": sum(c["cache_hit"] for c in calls), "live_calls": len(live),
            "failed_calls": sum(c.get("failed", False) for c in calls),
            "live_model_seconds": round(sum(live), 3) if live else None}


def run_batch(scs, engines, env, output, cache, mode):
    output.mkdir(parents=True, exist_ok=True)
    if (output / "results.json").exists():
        raise FileExistsError(f"results already exist in {output}")
    (output / "trace.jsonl").touch(exist_ok=False)
    llm = LLM(env, output, cache, mode)
    metadata = {"protocol": "scripted scenario replay", "model": env["MODEL"], **PARAMS,
                "scenarios": [sc["id"] for sc in scs]}
    rows, tr = [], llm.tracer
    with tr.span("WORKFLOW", "run", **metadata) as root:
        for sc in scs:
            for name, mod in engines:
                start = len(llm.log)
                with tr.span("WORKFLOW", f"{sc['id']} / {name}", scenario=sc["id"], baseline=name) as ws:
                    criteria, failures, res = {}, [], {}
                    try:
                        res = mod.run(sc, llm)
                        with tr.span("TASK", "score oracles") as ss:
                            criteria, failures = score(sc, res)
                            ss.update(criteria=criteria, failures=failures)
                        status = "fail" if failures else "pass"
                    except Exception as exc:
                        status = "error"
                        failures = [f"{type(exc).__name__} {exc}"]
                    calls = llm.log[start:]
                    row = {"scenario": sc["id"], "baseline": name, "category": sc["category"],
                           "pass": status == "pass", "status": status, "criteria": criteria, "failures": failures,
                           "files": {}, "detected": None, "notified": [], **res, "llm_calls": len(calls),
                           "calls": calls, **usage(calls)}
                    ws.update(passed=row["pass"], outcome=status, detected=row["detected"],
                              notified=row["notified"], llm_calls=len(calls))
                    rows.append(row)
                    print(f"{sc['id']:<20} {name:<6} {status.upper()} {failures}", flush=True)
        root.update(llm_calls=llm.calls, network_calls=llm.network, **usage(llm.log))
    summary = summarize(rows, [name for name, _ in engines])
    (output / "results.json").write_text(json.dumps({"run": metadata, "summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    return rows


def main(engines=ENGINES, cache=None, runs=HERE / "runs"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", nargs="*")
    parser.add_argument("--output-dir", type=Path, help="write a single batch export to this directory")
    parser.add_argument("--cache-dir", type=Path, help="folder for model replies, the default is the approach cache")
    parser.add_argument("--engine", choices=[name for name, _ in engines], help="run only this approach")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-cache", action="store_true", help="call the model every time and neither read nor write the cache")
    mode.add_argument("--force", action="store_true", help="call the model every time and overwrite the existing cache entries")
    mode.add_argument("--cache-only", action="store_true", help="use cached replies only and fail on a miss")
    args = parser.parse_args()
    engines = [(name, mod) for name, mod in engines if args.engine in (None, name)]
    tasks = yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))
    paths = sorted((ROOT / "data" / "test").glob("*.yaml"))
    unknown = set(args.scenarios) - {p.stem for p in paths}
    if unknown:
        parser.error(f"unknown scenarios {sorted(unknown)}")
    scs = [load(p, tasks) for p in paths if not args.scenarios or p.stem in args.scenarios]
    env = load_env()
    cache_dir = args.cache_dir or cache
    cache_mode = "off" if args.no_cache else "force" if args.force else "only" if args.cache_only else "use"
    model = env["MODEL"]
    rows = []
    try:
        if args.output_dir is not None:
            rows = run_batch(scs, engines, env, args.output_dir, cache_dir, cache_mode)
            print(f"Results {args.output_dir}")
        else:
            model_dir = runs / model_folder(model)
            check_model_folder(model_dir, model)
            for sc in scs:
                output = model_dir / sc["id"]
                with run_destination(output, force=True, model=model) as staged:
                    rows.extend(run_batch([sc], engines, env, staged, cache_dir, cache_mode))
                print(f"Results {output}")
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    summary = summarize(rows, [name for name, _ in engines])
    print(json.dumps(summary, indent=2))
    return int(any(r["status"] == "error" for r in rows))


if __name__ == "__main__":
    sys.exit(main())
