"""Export one run to flat tables: one row per returned row with every judge label, plus tasks, events, per-task
metrics, runs and systems. Same numbers as score.py (both use metrics.py). Tables are described in DATA.md.

    python3 export.py --run <run> [--public]

Writes data/<run>/a1_*.csv and systems.csv. --public is the cut that may be published: it drops every Exa row,
Exa's per-task metrics and runs, and events no other system found (Exa appears only in a1_summary_by_system.csv and
systems.csv, because Exa's terms restrict redistributing its output). The default export of your own run keeps
everything. No table holds page text.
"""
import argparse
import csv
import json
import sys

from common import HERE, NAME, SYSTEMS, TASK, TASKS, WINDOW, js_str, parse_day, run_dir
from metrics import load, summary

SYSTEM_ROWS = [  # system, vendor, product, settings, how the fields were passed, list price at the first run
    ("nc_fast", "NewsCatcher", "Agent API, POST /agent/runs", "mode=fast, max_rows=cap", "named in the query ('Capture these columns: ...')", "1,000 NCC per run of up to 50 rows, +50% for rows 51-100 (1 NCC = $0.001)"),
    ("nc_standard", "NewsCatcher", "Agent API, POST /agent/runs", "mode=standard, max_rows=cap", "named in the query", "3,000 NCC per run of up to 50 rows, +50% for rows 51-100"),
    ("nc_max", "NewsCatcher", "Agent API, POST /agent/runs", "mode=max, max_rows=cap", "named in the query", "6,000 NCC per run of up to 50 rows, +50% for rows 51-100"),
    ("exa_agent", "Exa", "Agent, POST /agent/runs", "effort=auto (the default), maxItems=cap", "outputSchema (JSON Schema)", "the cost the API reports (costDollars.total)"),
    ("exa_websets", "Exa", "Websets, POST /websets/v0/websets", "search.count=cap; entity and criteria derived by Websets", "one enrichment per field", "the cost the API reports; no enrichment cost was reported at the first run"),
    ("parallel_findall", "Parallel", "FindAll, ingest -> runs -> enrich", "generator=core, match_limit=cap, processor=base", "enrichment output schema", "$2 per run + $0.15 per match + $0.01 per enriched match"),
]


def write(out, name, cols, rows):
    with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if r.get(c) is None else r.get(c) for c in cols])
    print(f"  {name}.csv: {len(rows):,} rows")


def r4(x):
    return None if x is None else round(x, 4)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--public", action="store_true", help="no Exa rows: the cut that may be published")
    a = ap.parse_args()
    per, docs, meta = load(a.run)
    out = HERE / "data" / a.run
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.csv"):
        old.unlink()
    shown = [s for s in SYSTEMS if s in per and not (a.public and s.startswith("exa_"))]
    print(f"data/{a.run}/ ({'public cut' if a.public else 'full export'})")

    write(out, "a1_queries", ["task_id", "group", "task", "key_fields", "fields", "window_start", "window_end"],
          [{"task_id": t["id"], "group": t["group"], "task": t["task"], "key_fields": ";".join(t["keyFields"]),
            "fields": ";".join(f"{f['name']}:{f['type']}" for f in t["fields"]), "window_start": WINDOW[0],
            "window_end": WINDOW[1]} for t in TASKS])

    write(out, "systems", ["system", "name", "vendor", "product", "settings", "fields_passed_as", "list_price"],
          [dict(zip(["system", "vendor", "product", "settings", "fields_passed_as", "list_price"], r), name=NAME[r[0]])
           for r in SYSTEM_ROWS if r[0] in per])

    cols = ["system", "name", "tasks", "macro_f1", "macro_precision", "macro_recall", "micro_f1", "micro_precision",
            "micro_recall", "macro_f1_repeats_as_correct", "macro_precision_repeats_as_correct", "rows", "valid_rows",
            "distinct_events", "repeat_rows", "pool_events", "rows_no_readable_source", "valid_rows_fields_right",
            "runs_hit_cap", "failed_runs", "spend_usd", "usd_per_distinct_event", "median_minutes"]
    summ = []
    for s in SYSTEMS:  # every system, Exa included: aggregate only
        if s not in per:
            continue
        x = summary(per[s])
        summ.append({"system": s, "name": NAME[s], "tasks": x["tasks"], "macro_f1": r4(x["macro_f1"]),
                     "macro_precision": r4(x["macro_p"]), "macro_recall": r4(x["macro_r"]), "micro_f1": r4(x["micro_f1"]),
                     "micro_precision": r4(x["micro_p"]), "micro_recall": r4(x["micro_r"]),
                     "macro_f1_repeats_as_correct": r4(x["macro_f1_rows"]), "macro_precision_repeats_as_correct": r4(x["macro_p_rows"]),
                     "rows": x["rows"], "valid_rows": x["valid"], "distinct_events": x["events"], "repeat_rows": x["repeats"],
                     "pool_events": x["pool"], "rows_no_readable_source": x["unreadable"], "valid_rows_fields_right": x["fields_right"],
                     "runs_hit_cap": x["capped"], "failed_runs": x["failed"], "spend_usd": r4(x["cost"]),
                     "usd_per_distinct_event": r4(x["cost_per_event"]), "median_minutes": round(x["median_minutes"], 2)})
    write(out, "a1_summary_by_system", cols, summ)

    # One window per task, so a task is a query-window: the file name follows the repository's convention.
    mcols = ["task_id", "group", "system", "rows", "valid_rows", "distinct_events", "repeat_rows", "pool_events",
             "precision", "recall", "f1", "precision_repeats_as_correct", "f1_repeats_as_correct",
             "rows_no_readable_source", "hit_cap", "cost_usd", "minutes", "queue_minutes", "error"]
    mrows, calls = [], []
    for t in sorted(docs):
        for s in shown:
            if t not in per[s]:
                continue
            x = per[s][t]
            mrows.append({"task_id": t, "group": TASK[t]["group"], "system": s, "rows": x["rows"], "valid_rows": x["valid"],
                          "distinct_events": x["events"], "repeat_rows": x["repeats"], "pool_events": x["pool"],
                          "precision": r4(x["p"]), "recall": r4(x["r"]), "f1": r4(x["f1"]),
                          "precision_repeats_as_correct": r4(x["p_rows"]), "f1_repeats_as_correct": r4(x["f1_rows"]),
                          "rows_no_readable_source": x["unreadable"], "hit_cap": int(x["capped"]), "cost_usd": r4(x["cost"]),
                          "minutes": round(x["minutes"], 2), "queue_minutes": round(x["queue_minutes"], 2), "error": x["error"]})
    write(out, "a1_metrics_per_query_window", mcols, mrows)

    rrows, erows = [], []
    for t in sorted(docs):
        d = docs[t]
        seen = {}
        events = {}
        for r in d["rows"]:
            ev = r.get("event") if r["valid"] else None
            if ev is not None:
                events.setdefault(ev, []).append(r)
            if r["system"] not in shown:
                continue
            first = ev is not None and (r["system"], ev) not in seen
            if ev is not None:
                seen.setdefault((r["system"], ev), r.get("idx"))
            j = r["j"]
            rrows.append({"task_id": t, "system": r["system"], "row_index": r.get("idx"),
                          "source_url": js_str(r["row"].get("source_url") or ""),
                          "fields_json": json.dumps({k: v for k, v in r["row"].items() if k != "source_url"}, ensure_ascii=False),
                          "page_fetched_by": r.get("evidence"), "judge_qualifies": int(bool(j.get("qualifies"))),
                          "judge_supported": j.get("supported"), "valid": int(r["valid"]),
                          "judge_wrong_fields": ";".join(map(str, j.get("wrong_fields") or [])),
                          "judge_canonical_json": json.dumps(j.get("canonical") or {}, ensure_ascii=False),
                          "judge_reason": j.get("reason") or "", "event_id": f"{t}:{ev}" if ev is not None else "",
                          "first_of_event": int(first), "repeat_of_event": int(ev is not None and not first)})
        for ev, rs in sorted(events.items()):
            found = [s for s in SYSTEMS if any(r["system"] == s for r in rs)]
            visible = [s for s in found if s in shown]
            if not visible:
                continue  # in the public cut, an event only Exa found would expose Exa's output
            label_row = next(r for r in rs if r["system"] in shown)
            canon = label_row["j"].get("canonical") or {}
            label = " | ".join(js_str(canon.get(k) if canon.get(k) is not None else label_row["row"].get(k, "")) for k in TASK[t]["keyFields"])
            dates = [parse_day(((r["j"].get("canonical") or {}).get("event_date") or r["row"].get("event_date"))) for r in rs
                     if r["system"] in shown]
            dates = [x for x in dates if x]
            erows.append({"event_id": f"{t}:{ev}", "task_id": t, "label": label,
                          "first_date": min(dates).isoformat() if dates else "", "found_by": ";".join(visible),
                          "valid_rows": sum(1 for r in rs if r["system"] in shown)})
    write(out, "a1_rows", ["task_id", "system", "row_index", "source_url", "fields_json", "page_fetched_by",
                           "judge_qualifies", "judge_supported", "valid", "judge_wrong_fields", "judge_canonical_json",
                           "judge_reason", "event_id", "first_of_event", "repeat_of_event"], rrows)
    write(out, "a1_events", ["event_id", "task_id", "label", "first_date", "found_by", "valid_rows"], erows)

    for t in sorted(docs):
        for s in shown:
            if t not in per[s]:
                continue
            f = run_dir(a.run) / "results" / s / f"{t}.json"
            raw = json.loads(f.read_text(encoding="utf-8"))
            calls.append({"task_id": t, "system": s, "rows_returned": len(raw.get("rows") or []),
                          "cost_usd": raw.get("costUsd"), "minutes": round((raw.get("latencyMs") or 0) / 60000, 2),
                          "queue_minutes": round((raw.get("queueMs") or 0) / 60000, 2), "error": raw.get("error") or ""})
    write(out, "a1_calls", ["task_id", "system", "rows_returned", "cost_usd", "minutes", "queue_minutes", "error"], calls)
    return 0


if __name__ == "__main__":
    sys.exit(main())
