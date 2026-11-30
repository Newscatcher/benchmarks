"""Per-task metrics for one run, computed from the merged rows and the raw results. score.py and export.py both use
this, so the published tables and scores.md always agree.

Per system and task:
- distinct precision = distinct valid events / rows returned (a repeat, an invalid row and an unreadable source all
  count as misses): the headline precision;
- pooled recall = distinct valid events the system found / events in the task's pool (every distinct valid event any
  system found);
- F1 = harmonic mean of the two;
- precision and F1 "repeats as correct" = valid rows / rows, the view where a repeated event still counts.
A run that failed or timed out scores what it returned (usually nothing). A task a system did not run is left out
of that system's averages.
"""
import json
from statistics import mean, median

from common import SYSTEMS, TASK, run_dir


def f1(p, r):
    return 2 * p * r / (p + r) if p + r else 0.0


def load(run: str):
    """(per, docs, meta): per[system][task] = metrics, docs[task] = the merged file, meta = run.json."""
    rd = run_dir(run)
    mdir = rd / "merged"
    if not mdir.is_dir():
        raise SystemExit(f"{mdir} missing: run merge.py --run {run} first")
    meta = json.loads((rd / "run.json").read_text()) if (rd / "run.json").exists() else {}
    cap = int(meta.get("rows", 50))
    docs = {}
    for f in sorted(mdir.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("task") in TASK:
            docs[d["task"]] = d
    per = {s: {} for s in SYSTEMS}
    for t, d in docs.items():
        pool = d["totalEvents"]
        by_sys = {}
        for r in d["rows"]:
            by_sys.setdefault(r["system"], []).append(r)
        for s in SYSTEMS:
            rf = rd / "results" / s / f"{t}.json"
            if not rf.exists():
                continue
            raw = json.loads(rf.read_text(encoding="utf-8"))
            rows = by_sys.get(s, [])
            valid = [r for r in rows if r["valid"]]
            events = {r["event"] for r in valid if r.get("event") is not None}
            n = len(rows)
            p_dist = len(events) / n if n else 0.0
            p_rows = len(valid) / n if n else 0.0
            rec = len(events) / pool if pool else 0.0
            per[s][t] = {
                "rows": n, "valid": len(valid), "events": len(events), "repeats": len(valid) - len(events), "pool": pool,
                "p": p_dist, "r": rec, "f1": f1(p_dist, rec), "p_rows": p_rows, "f1_rows": f1(p_rows, rec),
                "unreadable": sum(r["j"].get("supported") == "unverifiable" for r in rows),
                "fields_right": sum(not r["j"].get("wrong_fields") for r in valid),
                "event_ids": events,
                "cost": raw.get("costUsd") or 0.0, "minutes": (raw.get("latencyMs") or 0) / 60000,
                "queue_minutes": (raw.get("queueMs") or 0) / 60000,
                "capped": len(raw.get("rows") or []) >= cap, "error": raw.get("error") or "",
            }
    return {s: v for s, v in per.items() if v}, docs, meta


def summary(per_s: dict) -> dict:
    """Macro (per task, then averaged) and micro (totals first) figures for one system."""
    m = list(per_s.values())
    rows = sum(x["rows"] for x in m)
    events = sum(x["events"] for x in m)
    pool = sum(x["pool"] for x in m)
    valid = sum(x["valid"] for x in m)
    cost = sum(x["cost"] for x in m)
    mp = events / rows if rows else 0.0
    mr = events / pool if pool else 0.0
    mins = sorted(x["minutes"] for x in m)
    return {
        "tasks": len(m), "macro_f1": mean(x["f1"] for x in m), "macro_p": mean(x["p"] for x in m),
        "macro_r": mean(x["r"] for x in m), "macro_f1_rows": mean(x["f1_rows"] for x in m),
        "macro_p_rows": mean(x["p_rows"] for x in m), "micro_f1": f1(mp, mr), "micro_p": mp, "micro_r": mr,
        "rows": rows, "valid": valid, "events": events, "repeats": valid - events, "pool": pool,
        "unreadable": sum(x["unreadable"] for x in m), "fields_right": sum(x["fields_right"] for x in m),
        "capped": sum(x["capped"] for x in m), "failed": sum(bool(x["error"]) for x in m),
        "cost": cost, "cost_per_event": cost / events if events else None,
        "median_minutes": median(mins) if mins else 0.0,
        "p90_minutes": mins[min(len(mins) - 1, int(round(0.9 * (len(mins) - 1))))] if mins else 0.0,
    }
