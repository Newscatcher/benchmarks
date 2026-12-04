"""Merge events that are the same real-world event, across all systems in a task.

judge.py groups valid rows by exact canonical key text, so one event can split into several ("parliamentary" vs
"parliamentary election", "Honor X9e Pro" vs "X9e Pro"). A split inflates the pool every system's recall is measured
against, turns a found event into a miss, and hides a repeated row.

Candidate pairs are events whose key fields overlap (at least half the words of the shorter value, averaged over the
key fields) and, for tasks keyed by date, whose dates are within 3 days. Each pair goes to the judge model in its own
call; batching pairs drifts verdicts toward "same". Confirmed pairs merge, most similar first, but never into a group
that holds a pair the judge called different. Rows and their validity are unchanged; only event ids change.

Writes runs/<run>/merged/<task>.json: every row with its merged event id, the pool size (totalEvents), and every
checked pair with its verdict. Verdicts are cached in runs/<run>/cache/.

    python3 merge.py --run <run> [--tasks a,b] [--judge model] [--max-pairs 8000] [--offline] [--out merged]

--max-pairs caps the pairs checked per task, most similar first. --offline uses cached verdicts only (an uncached
pair is left unmerged and does not block other merges). To audit the merges with a second judge, run again with
--judge <other model> --out merged-<name> and compare the folders. Key: OPENROUTER_API_KEY.
"""
import argparse
import concurrent.futures as cf
import json
import os
import sys
import threading
import urllib.parse

from common import JUDGE, ask_json, js_json, js_slice, js_str, model_tag, norm_merge, parse_ts, read_jsonl, run_dir, select_tasks, sha16

LOCK = threading.Lock()
SYSTEM = """You deduplicate a benchmark's pool of events. Decide whether EVENT A and EVENT B are the SAME real-world event, i.e. one row of the task's dataset, so a dataset listing both would contain a duplicate.
Same event: the same occurrence reported with different wording, spellings, translations, more or less specific names or places, different counts or amounts from different reports, or dates a few days apart (announcement vs report).
Different events: different entities, different products or models (e.g. "Pro" vs "Pro Max" when the task lists models), different campaigns, deals, rounds, cases or incidents involving the same entity, different places, or clearly different dates.
Reply with JSON only: {"same": true|false, "reason": "<= 15 words"}"""


def words(s):
    return {w for w in norm_merge(s).split(" ") if len(w) > 1}


def overlap(a, b):
    """Share of the smaller word set found in the other (0..1); 0 when either is empty."""
    A, B = words(a), words(b)
    if not A or not B:
        return 0.0
    return sum(1 for w in A if w in B) / min(len(A), len(B))


def ts(r):
    canon = r["j"].get("canonical") or {}
    v = canon.get("event_date")
    if v is None:
        v = r["row"].get("event_date")
    return parse_ts(("" if v is None else js_str(v))[:10])


def vals(r, k):
    out = [r["row"].get(k), (r["j"].get("canonical") or {}).get(k)]
    return [v for v in out if v is not None and v != ""]


def host(url):
    try:
        h = urllib.parse.urlsplit(js_str(url)).hostname or ""
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def describe(rows):
    lines = []
    for r in rows[:3]:
        fields = {k: v for k, v in r["row"].items() if k != "source_url"}
        note = js_slice(js_str(r["j"].get("reason") if r["j"].get("reason") is not None else ""), 120)
        lines.append(f"  - {js_slice(js_json(fields), 400)} (source: {host(r['row'].get('source_url'))}; judge note: {note})")
    return "\n".join(lines)


class Cache:
    def __init__(self, path):
        self.path = path
        self.map = {x["key"]: x for x in read_jsonl(path)}
        self.spend = 0.0
        self.misses = 0

    def put(self, key, v):
        with LOCK:
            self.map[key] = {"key": key, **v}
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, **v}, ensure_ascii=False) + "\n")


def same_event(cache, model, offline, t, a, b):
    """True or False from the judge, or None when it could not answer (offline miss, or 8 failed attempts)."""
    user = (f"TASK (defines what one row is): {t['task']}\nKEY FIELDS: {', '.join(t['keyFields'])}\n\n"
            f"EVENT A, as reported in {len(a)} row(s):\n{describe(a)}\n\n"
            f"EVENT B, as reported in {len(b)} row(s):\n{describe(b)}")
    key = sha16(f"{model}|{user}")
    if key in cache.map:
        return bool(cache.map[key].get("same"))
    if offline:
        with LOCK:
            cache.misses += 1
        return None
    v, cost = ask_json(model, SYSTEM, user, 1500, 90)
    with LOCK:
        cache.spend += cost
    if not isinstance(v, dict):
        return None
    v = {"same": bool(v.get("same")), "reason": str(v.get("reason") or "")}
    cache.put(key, v)
    return v["same"]


def merge_task(t, doc, cache, model, offline, max_pairs):
    rows = doc["rows"]
    by_event = {}
    for r in rows:
        if r["valid"] and r.get("event") is not None:
            by_event.setdefault(r["event"], []).append(r)
    ids = list(by_event)
    text_keys = [k for k in t["keyFields"] if k != "event_date"]
    date_keyed = "event_date" in t["keyFields"]

    pairs = []
    for x in range(len(ids)):
        for y in range(x + 1, len(ids)):
            best = 0.0
            for ra in by_event[ids[x]]:
                for rb in by_event[ids[y]]:
                    if date_keyed:
                        da, db = ts(ra), ts(rb)
                        if da is not None and db is not None and abs(da - db) > 3 * 86400:
                            continue
                    s = 0.0
                    for k in text_keys:
                        m = 0.0
                        for va in vals(ra, k):
                            for vb in vals(rb, k):
                                m = max(m, overlap(va, vb))
                        s += m
                    best = max(best, s / len(text_keys) if text_keys else 1.0)
            if best >= 0.5:
                pairs.append({"a": ids[x], "b": ids[y], "sim": best})
    pairs.sort(key=lambda p: -p["sim"])
    checked = pairs[:max_pairs]

    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        verdicts = list(ex.map(lambda p: same_event(cache, model, offline, t, by_event[p["a"]], by_event[p["b"]]), checked))
    verdict = {f"{p['a']}|{p['b']}": v for p, v in zip(checked, verdicts)}

    parent = {i: i for i in ids}

    def find(x):
        while parent[x] != x:
            x = parent[x]
        return x

    for p in checked:
        if verdict.get(f"{p['a']}|{p['b']}") is not True:
            continue
        ra, rb = find(p["a"]), find(p["b"])
        if ra == rb:
            continue
        A = [i for i in ids if find(i) == ra]
        B = [i for i in ids if find(i) == rb]
        if any(verdict.get(f"{i}|{j}") is False or verdict.get(f"{j}|{i}") is False for i in A for j in B):
            continue  # no merging past an explicit "different"
        parent[rb] = ra
    roots = {}
    for i in ids:
        roots.setdefault(find(i), len(roots))
    for r in rows:
        if r["valid"] and r.get("event") is not None and r["event"] in parent:
            r["event"] = roots[find(r["event"])]
    return {**doc, "totalEvents": len(roots), "reclusteredFrom": len(ids), "mergeJudge": model,
            "pairs": [{**p, "same": verdict.get(f"{p['a']}|{p['b']}")} for p in checked]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--tasks", help="comma-separated task ids (default: all)")
    ap.add_argument("--judge", default=JUDGE, help=f"OpenRouter model id (default {JUDGE})")
    ap.add_argument("--max-pairs", type=int, default=8000)
    ap.add_argument("--offline", action="store_true", help="cached verdicts only")
    ap.add_argument("--out", default="merged", help="output folder under runs/<run>/ (default merged)")
    a = ap.parse_args()
    if not a.offline and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("OPENROUTER_API_KEY is not set (or use --offline)")
    rd = run_dir(a.run)
    if not (rd / "judged").is_dir():
        raise SystemExit(f"{rd / 'judged'} missing: run judge.py --run {a.run} first")
    (rd / "cache").mkdir(exist_ok=True)
    out = rd / a.out
    out.mkdir(exist_ok=True)
    cache = Cache(rd / "cache" / f"same-event-{model_tag(a.judge)}.jsonl")
    merged_total = checked_total = 0
    for t in select_tasks(a.tasks):
        f = rd / "judged" / f"{t['id']}.json"
        if not f.exists():
            continue
        doc = merge_task(t, json.loads(f.read_text(encoding="utf-8")), cache, a.judge, a.offline, a.max_pairs)
        (out / f"{t['id']}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
        merged_total += doc["reclusteredFrom"] - doc["totalEvents"]
        checked_total += len(doc["pairs"])
        print(f"{t['id']:32s} {doc['reclusteredFrom']:5d} -> {doc['totalEvents']:5d} events ({len(doc['pairs'])} pairs checked)", flush=True)
    print(f"{checked_total} pairs checked, {merged_total} events merged; judge spend this pass ${cache.spend:.2f}")
    if a.offline:
        print(f"offline: {cache.misses} pairs had no cached verdict (left unmerged)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
