"""Build an event dataset for every task with every system, and save each system's rows, cost and timing.

Every system gets the same text: the task sentence from queries.json, then the frozen prompt suffix ("Return up to 50
rows, one per distinct qualifying event, ..."), plus the task's fields in the form each API takes (see SYSTEMS.md):
- nc_fast, nc_standard, nc_max: NewsCatcher Agent API, POST /agent/runs {query, mode, max_rows}. The API takes no
  schema, so the fields go into the query as "Capture these columns: ...", as its documentation advises.
- exa_agent: Exa agent, POST /agent/runs {query, effort: auto, outputSchema}.
- exa_websets: Exa Websets, POST /websets/v0/websets {search: {query, count}, enrichments: one per field}.
- parallel_findall: Parallel FindAll, ingest(task) -> create(generator core, match_limit) -> enrich(processor base).

Writes runs/<run>/results/<system>/<task>.json: {system, taskId, rows, costUsd, latencyMs, error, raw}, and
runs/<run>/run.json with the row cap. One attempt per task and system: a failed or timed-out run is saved with its
error and scores 0. Rerunning the command retries only runs that have no result file or ended with an error, so run
it once if you want the one-attempt rule.

    python3 run.py --run <run> [--rows 50|100] [--systems a,b] [--tasks a,b]

--rows 100 raises the cap to 100 everywhere (max_rows, maxItems, count, match_limit) and says "up to 100 rows" in the
prompt. Use a separate run id for it.

Keys: NC_AGENT_KEY (or NC_KEY), EXA_KEY, PARALLEL_KEY. A system whose key is missing is skipped.
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone

from common import QUERIES, SYSTEMS, http_json, redact, run_dir, select_tasks

NC_KEY = os.environ.get("NC_AGENT_KEY") or os.environ.get("NC_KEY", "")
EXA_KEY = os.environ.get("EXA_KEY", "")
PAR_KEY = os.environ.get("PARALLEL_KEY", "")
NC_BASE = "https://api.newscatcherapi.com/agent"
EXA = "https://api.exa.ai"
WS = "https://api.exa.ai/websets/v0"
PAR = "https://api.parallel.ai/v1beta/findall"
NCC = {"fast": 1000, "standard": 3000, "max": 6000}  # list price per run of up to 50 rows; 1 NCC = $0.001
FINDALL_FIXED, FINDALL_PER_MATCH, FINDALL_ENRICH_PER_MATCH = 2.00, 0.15, 0.01  # generator core, processor base
ROWS = 50
LOCK = threading.Lock()


def log(*a):
    with LOCK:
        print(time.strftime("%H:%M:%S"), *a, flush=True)


def call(method, url, headers, body=None, tries=8):
    """HTTP with retries on 429, 5xx and network errors."""
    for attempt in range(tries):
        s, d = http_json(method, url, headers, body)
        if s is not None and s != 429 and s < 500:
            return s, d
        time.sleep(min(60, 5 * (attempt + 1)))
    return s, d


# ---------------------------------------------------------------- the task as every system sees it
def task_prompt(t, suffix):
    return f"{t['task']}\n{suffix}"


def output_schema(t):
    props = {}
    for f in t["fields"]:
        props[f["name"]] = {"type": [f["type"], "null"] if f.get("nullable") else f["type"], "description": f["description"]}
    return {"type": "object", "additionalProperties": False, "required": ["rows"],
            "properties": {"rows": {"type": "array", "maxItems": ROWS, "description": "One row per distinct qualifying event. No duplicates.",
                                    "items": {"type": "object", "additionalProperties": False, "properties": props,
                                              "required": [f["name"] for f in t["fields"]]}}}}


def columns_line(t):
    return "Capture these columns: " + "; ".join(f"{f['name']} ({f['description']})" for f in t["fields"]) + "."


def _words(s):
    return set(re.sub(r"[^a-z0-9]+", " ", str(s).lower()).split())


def map_columns(t, row):
    """Copy an agent column onto a task field when the names clearly match (e.g. company_or_organisation -> company).
    Original columns stay in the row; the judge sees everything and writes canonical key values itself."""
    out = dict(row)
    for f in t["fields"]:
        n = f["name"]
        if n in out and out[n] not in (None, ""):
            continue
        nt = _words(n) - {"usd", "millions", "billions"}
        for c in row:
            ct = _words(c)
            if nt and ct and (nt <= ct or ct <= nt):
                out[n] = row[c]
                break
    return out


def result(system, t, rows, cost, t0, error=None, raw=None):
    return {"system": system, "taskId": t["id"], "rows": rows, "costUsd": round(cost, 4),
            "latencyMs": int((time.time() - t0) * 1000), "error": error, "raw": raw}


# ---------------------------------------------------------------- NewsCatcher Agent API
def run_nc(t, mode, suffix):
    h = {"x-api-key": NC_KEY}
    body = {"query": f"{task_prompt(t, suffix)}\n{columns_line(t)}", "mode": mode, "max_rows": ROWS}
    t0 = time.time()
    for _ in range(360):  # plans cap concurrent runs: wait up to 3 hours for a free slot, and ride out network errors
        s, d = http_json("POST", NC_BASE + "/runs", h, body)
        if s is not None and s != 429 and s < 500:
            break
        time.sleep(30)
    if s not in (200, 201, 202) or not d.get("run_id"):
        return result(f"nc_{mode}", t, [], 0, t0, f"create_failed {s}: {redact(json.dumps(d))[:300]}")
    rid = d["run_id"]
    t_sub = time.time()
    log(f"nc_{mode}", t["id"], "submitted", f"after {t_sub - t0:.0f} s in queue")
    while time.time() - t_sub < 120 * 60:
        time.sleep(20)
        s, d = http_json("GET", f"{NC_BASE}/runs/{rid}", h)
        if s == 200 and d.get("status") in ("succeeded", "failed", "cancelled"):
            rows = [map_columns(t, r) for r in (d.get("rows") or [])]
            extra = max(0, (len(rows) - 1) // 50)  # rows 51-100 cost half as much again
            cost = (NCC[mode] + extra * NCC[mode] // 2) / 1000 if d.get("status") == "succeeded" else 0
            err = None if d["status"] == "succeeded" else f"{d['status']}: {redact(d.get('error'))[:200]}"
            r = result(f"nc_{mode}", t, rows, cost, t_sub, err, d)
            r["queueMs"] = int((t_sub - t0) * 1000)  # time waiting for a slot; latencyMs is run time only
            return r
    return result(f"nc_{mode}", t, [], 0, t_sub, f"timeout after 120 min (run {rid})")


# ---------------------------------------------------------------- Exa agent
def run_exa_agent(t, suffix):
    h = {"x-api-key": EXA_KEY, "Authorization": f"Bearer {EXA_KEY}"}
    t0 = time.time()
    s, d = call("POST", EXA + "/agent/runs", h, {"query": task_prompt(t, suffix), "effort": "auto", "outputSchema": output_schema(t)})
    if s not in (200, 201, 202) or not d.get("id"):
        return result("exa_agent", t, [], 0, t0, f"create_failed {s}: {redact(json.dumps(d))[:300]}")
    rid = d["id"]
    log("exa_agent", t["id"], "submitted")
    while time.time() - t0 < 60 * 60:
        time.sleep(10)
        s, run = http_json("GET", f"{EXA}/agent/runs/{rid}", h)
        if s != 200 or run.get("status") in ("queued", "running"):
            continue
        out = run.get("output") or {}
        grounding = out.get("grounding") or []
        rows = []
        for i, row in enumerate((out.get("structured") or {}).get("rows") or []):
            if not str(row.get("source_url") or "").startswith("http"):  # no URL in the row: take its first citation
                g = next((x for x in grounding if x.get("field") == f"structured.rows[{i}]"), None)
                if g and (g.get("citations") or [{}])[0].get("url"):
                    row = {**row, "source_url": g["citations"][0]["url"]}
            rows.append(row)
        cost = (run.get("costDollars") or {}).get("total") or 0
        err = None if run.get("status") == "completed" else f"{run.get('status')}: {redact(json.dumps(run.get('error')))[:200]}"
        return result("exa_agent", t, rows, cost, t0, err, run)
    return result("exa_agent", t, [], 0, t0, f"timeout after 60 min (run {rid})")


# ---------------------------------------------------------------- Exa Websets
def ws_format(f):
    if f["name"] == "source_url":
        return "url"
    if f["name"] == "event_date":
        return "date"
    return "number" if f["type"] in ("integer", "number") else "text"


def run_websets(t, suffix):
    h = {"x-api-key": EXA_KEY}
    enr = [{"description": f"{f['name']}: {f['description']}", "format": ws_format(f)} for f in t["fields"]]
    body = {"search": {"query": task_prompt(t, suffix), "count": ROWS}, "enrichments": enr,
            "externalId": f"a1-{t['id']}-{int(time.time())}"}
    t0 = time.time()
    s, d = call("POST", WS + "/websets", h, body)
    if s not in (200, 201, 202) or not d.get("id"):
        return result("exa_websets", t, [], 0, t0, f"create_failed {s}: {redact(json.dumps(d))[:400]}")
    wid = d["id"]
    log("exa_websets", t["id"], "submitted")
    web = d
    while time.time() - t0 < 120 * 60:
        time.sleep(20)
        s, web = http_json("GET", f"{WS}/websets/{wid}", h)
        if s == 200 and web.get("status") == "idle":
            break
    timed_out = web.get("status") != "idle"
    items, cursor = [], None
    while True:
        s, page = call("GET", f"{WS}/websets/{wid}/items?limit=100" + (f"&cursor={cursor}" if cursor else ""), h)
        if s != 200:
            break
        items += page.get("data") or []
        cursor = page.get("nextCursor")
        if not page.get("hasMore") or not cursor:
            break
    field_of = {e.get("id"): str(e.get("description") or "").split(":", 1)[0].strip() for e in web.get("enrichments") or []}
    rows = []
    for it in items:
        props = it.get("properties") or {}
        row = {}
        for er in it.get("enrichments") or []:
            name = field_of.get(er.get("enrichmentId"))
            res = er.get("result")
            if name:
                row[name] = (res[0] if isinstance(res, list) and len(res) == 1 else res) if res else None
        ent_url = props.get("url")
        if props.get("type") == "article" and ent_url:
            row["source_url"] = ent_url  # the item is the article itself
        elif not str(row.get("source_url") or "").startswith("http"):
            row["source_url"] = ent_url
        row["_entity"] = {k: props.get(k) for k in ("type", "url", "description") if props.get(k)}
        for v in props.values():
            if isinstance(v, dict) and v.get("name") and t["keyFields"][0] not in row:
                row[t["keyFields"][0]] = v["name"]
        rows.append(row)
    # The API reports search cost; at the time of the first run it reported no enrichment cost, so this is a floor.
    cost = sum(((sr.get("costDollars") or {}).get("total") or 0) for sr in web.get("searches") or [])
    cost += sum(((e.get("costDollars") or {}).get("total") or 0) for e in web.get("enrichments") or [])
    web["_items"] = items
    return result("exa_websets", t, rows, cost, t0, "timeout after 120 min" if timed_out else None, web)


# ---------------------------------------------------------------- Parallel FindAll
def run_findall(t, suffix):
    h = {"x-api-key": PAR_KEY}
    t0 = time.time()
    s, spec = call("POST", PAR + "/ingest", h, {"objective": t["task"]})
    if s != 200 or not spec.get("match_conditions"):
        return result("parallel_findall", t, [], 0, t0, f"ingest_failed {s}: {redact(json.dumps(spec))[:300]}")
    body = {"objective": spec.get("objective") or t["task"], "entity_type": spec["entity_type"],
            "match_conditions": spec["match_conditions"], "generator": "core", "match_limit": ROWS}
    s, d = call("POST", PAR + "/runs", h, body)
    if s not in (200, 201, 202) or not d.get("findall_id"):
        return result("parallel_findall", t, [], 0, t0, f"create_failed {s}: {redact(json.dumps(d))[:300]}")
    fid = d["findall_id"]
    log("parallel_findall", t["id"], "submitted", spec["entity_type"], len(spec["match_conditions"]), "conditions")
    props = {f["name"]: {"type": "string", "description": f["description"]} for f in t["fields"]}
    s, e = call("POST", f"{PAR}/runs/{fid}/enrich", h, {"processor": "base", "output_schema": {"type": "json", "json_schema": {
        "type": "object", "properties": props, "required": list(props), "additionalProperties": False}}})
    enrich_err = None if s in (200, 201, 202) else f"enrich_failed {s}: {redact(json.dumps(e))[:200]}"
    run = d
    while time.time() - t0 < 120 * 60:
        time.sleep(20)
        s, run = http_json("GET", f"{PAR}/runs/{fid}", h)
        if s == 200 and not (run.get("status") or {}).get("is_active", True):
            break
    s, res = call("GET", f"{PAR}/runs/{fid}/result", h)
    matched = [c for c in ((res.get("candidates") or []) if s == 200 else []) if c.get("match_status") == "matched"]
    rows = []
    for c in matched:
        out = c.get("output") or {}
        row = {}
        for f in t["fields"]:
            v = (out.get(f["name"]) or {}).get("value") if isinstance(out.get(f["name"]), dict) else None
            if v not in (None, ""):
                row[f["name"]] = v
        if not row.get(t["keyFields"][0]):
            row[t["keyFields"][0]] = c.get("name")
        if not str(row.get("source_url") or "").startswith("http"):  # no URL field: take the first citation
            cites = [ci.get("url") for b in (c.get("basis") or []) for ci in (b.get("citations") or []) if ci.get("url")]
            row["source_url"] = cites[0] if cites else c.get("url")
        row["_entity"] = {"name": c.get("name"), "url": c.get("url"), "description": c.get("description")}
        rows.append(row)
    enriched = sum(1 for c in matched if any((v or {}).get("type") == "enrichment" for v in (c.get("output") or {}).values() if isinstance(v, dict)))
    cost = FINDALL_FIXED + FINDALL_PER_MATCH * len(matched) + FINDALL_ENRICH_PER_MATCH * enriched  # price list
    st = run.get("status") or {}
    err = enrich_err
    if st.get("is_active", False):
        err = "timeout after 120 min"
    elif st.get("status") != "completed":
        err = f"{st.get('status')}: {st.get('termination_reason')}"
    elif st.get("termination_reason") == "insufficient_funds":  # the account ran dry: a truncated list, not FindAll's stop
        err = "insufficient_funds: account balance ran out mid-run"
    return result("parallel_findall", t, rows, cost, t0, err, {"spec": spec, "run": run, "result": res})


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True, help="run id, e.g. 2026-11-24")
    ap.add_argument("--rows", type=int, default=50, choices=(50, 100), help="row cap for every system")
    ap.add_argument("--systems", default=",".join(SYSTEMS))
    ap.add_argument("--tasks", help="comma-separated task ids (default: all)")
    a = ap.parse_args()
    global ROWS
    ROWS = a.rows
    suffix = QUERIES["prompt_suffix"]
    if ROWS != 50:
        assert "Return up to 50 rows" in suffix
        suffix = suffix.replace("Return up to 50 rows", f"Return up to {ROWS} rows")
    tasks = select_tasks(a.tasks)
    systems = a.systems.split(",")
    unknown = [s for s in systems if s not in SYSTEMS]
    if unknown:
        raise SystemExit(f"unknown systems: {unknown}")
    need = {"nc_": NC_KEY, "exa_": EXA_KEY, "parallel_": PAR_KEY}
    skipped = [s for s in systems if any(s.startswith(p) and not k for p, k in need.items())]
    if skipped:
        log("no key, skipped:", ",".join(skipped))
        systems = [s for s in systems if s not in skipped]
    if not systems:
        raise SystemExit("no system has its key set: nothing to run (see .env.example)")

    rd = run_dir(a.run)
    rd.mkdir(parents=True, exist_ok=True)
    meta = rd / "run.json"
    m = json.loads(meta.read_text()) if meta.exists() else {}
    if m.get("rows", ROWS) != ROWS:
        raise SystemExit(f"run {a.run} was started with --rows {m['rows']}; use a new run id")
    m.update({"run": a.run, "rows": ROWS, "window": QUERIES["window"], "prompt_suffix": suffix})
    m.setdefault("started_utc", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    meta.write_text(json.dumps(m, indent=1, ensure_ascii=False) + "\n")

    out = rd / "results"
    jobs = []
    for s in systems:
        (out / s).mkdir(parents=True, exist_ok=True)
        for t in tasks:
            f = out / s / f"{t['id']}.json"
            if f.exists() and not json.loads(f.read_text()).get("error"):
                continue
            jobs.append((s, t, f))
    log(len(jobs), "jobs:", len(tasks), "tasks x", ",".join(systems), f"at {ROWS} rows")

    def run(s, t):
        if s.startswith("nc_"):
            return run_nc(t, s[3:], suffix)
        if s == "exa_agent":
            return run_exa_agent(t, suffix)
        if s == "exa_websets":
            return run_websets(t, suffix)
        return run_findall(t, suffix)

    with cf.ThreadPoolExecutor(max_workers=60) as ex:
        futs = {}
        for s, t, f in jobs:
            futs[ex.submit(run, s, t)] = (s, t, f)
            time.sleep(1.0)
        for fut in cf.as_completed(futs):
            s, t, f = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = result(s, t, [], 0, time.time(), f"crashed: {redact(f'{type(e).__name__}: {e}')[:200]}")
            f.write_text(json.dumps(r, indent=1, ensure_ascii=False))
            log("done", s, t["id"], f"{len(r['rows'])} rows, ${r['costUsd']:.2f}, {r['latencyMs'] / 60000:.1f} min", r["error"] or "")
    m["finished_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta.write_text(json.dumps(m, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
