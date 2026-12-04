"""Judge every returned row against the page it cites, then group valid rows into events.

For each row:
1. Fetch the cited page: a plain fetch first, then NewsCatcher's by-link lookup, ScrapingBee, Jina Reader and Exa's
   contents API, in that order, until one returns text. If the text is thin (under 2,000 characters) or never names
   the row's entity, the row is re-read through the other fetchers and the copy that names the entity wins. The same
   chain runs for every system; a fetcher without a key is skipped.
2. One judge call (default Gemini 3.8 Flash, temperature 0) sees the task, the key fields, the row and up to 7,000
   characters of the page, and decides whether the row qualifies (criteria and date window) and whether the page
   supports it. It also names contradicted fields and writes a canonical value for each key field.
3. A row is valid when it qualifies and the page supports it ("yes" or "partial").

Valid rows with the same canonical key fields (and, for tasks keyed by date, dates within 3 days) form one event.
merge.py then merges events that are the same real-world event.

Writes runs/<run>/judged/<task>.json. Pages and verdicts are cached in runs/<run>/cache/, so a rerun pays only for
what is new.

    python3 judge.py --run <run> [--tasks a,b] [--judge model] [--concurrency 16] [--offline]

--offline makes no network calls: it judges from the cache only and lists any row it could not, so a run can be
re-scored from its labels. Keys: OPENROUTER_API_KEY (judge); optional NC_KEY (by-link lookup), SCRAPINGBEE_KEY,
EXA_KEY (contents API).
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import threading
import urllib.parse

from common import (JUDGE, SYSTEMS, WINDOW, ask_json, http_json, http_text, js_json, js_str, model_tag, norm,
                    parse_ts, read_jsonl, run_dir, select_tasks, sha16)

OFFLINE = False
LOCK = threading.Lock()
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36"


# ---------------------------------------------------------------- pages
class Pages:
    """The evidence cache: one JSON line per fetch, keyed by URL (or "<url>|<fetcher>" for a re-read). Later lines win."""

    def __init__(self, path):
        self.path = path
        self.map = {e["url"]: e for e in read_jsonl(path)}
        self.misses = 0

    def put(self, key, e):
        with LOCK:
            self.map[key] = e
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps({**e, "url": key}, ensure_ascii=False) + "\n")


def none(url):
    return {"url": url, "ok": False, "method": "none", "title": "", "text": ""}


def html_date(html):
    """Publication date from common meta tags, JSON-LD or <time>."""
    pats = [
        r"""<meta[^>]+(?:property|name|itemprop)=["'](?:article:published_time|og:published_time|datePublished|pubdate|publishdate|date|dc\.date|sailthru\.date|parsely-pub-date)["'][^>]*content=["']([^"']+)["']""",
        r"""<meta[^>]+content=["']([^"']+)["'][^>]*(?:property|name|itemprop)=["'](?:article:published_time|og:published_time|datePublished|pubdate)["']""",
        r'"datePublished"\s*:\s*"([^"]+)"',
        r"""<time[^>]+datetime=["']([^"']+)["']""",
    ]
    for p in pats:
        m = re.search(p, html, re.I)
        if m and re.search(r"\d{4}-\d{2}-\d{2}", m.group(1)):
            return m.group(1)[:10]
    return None


def _strip(s):
    s = re.sub(r"<[^>]+>", " ", s).replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    s = re.sub(r"&#39;|&rsquo;|&lsquo;", "'", s)
    return re.sub(r"\s+", " ", s).strip()


def html_to_text(html, whole_page=False):
    """Title and text: the <p> paragraphs, or the whole page when they are under 400 characters (or whole_page)."""
    m = re.search(r"<title[^>]*>([\s\S]*?)</title>", html, re.I)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    clean = re.sub(r"<(script|style|noscript|svg|nav|footer|header)[\s\S]*?</\1>", " ", html, flags=re.I)
    clean = re.sub(r"<!--[\s\S]*?-->", " ", clean)
    text = "" if whole_page else _strip("\n".join(re.findall(r"<p[^>]*>([\s\S]*?)</p>", clean, re.I)))
    if len(text) < 400:
        text = _strip(clean)
    return _strip(title), text


def fetch_direct(url):
    r = http_text(url, {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}, 20)
    if not r or not (200 <= r[0] < 300) or not ("html" in r[1] or "text" in r[1]):
        return None
    title, text = html_to_text(r[2])
    if len(text) < 300:
        return None
    return {"url": url, "ok": True, "method": "direct", "title": title, "text": text[:12000], "published": html_date(r[2])}


def fetch_newscatcher(url):
    key = os.environ.get("NC_KEY")
    if not key:
        return None
    s, d = http_json("POST", "https://v3-api.newscatcherapi.com/api/search_by_link", {"x-api-token": key}, {"links": [url]}, 30)
    a = (d.get("articles") or [None])[0] if s == 200 else None
    if not a:
        return None
    text = f"{a.get('description') or ''}\n{a.get('content') or ''}".strip()
    if len(text) < 200:
        return None
    return {"url": url, "ok": True, "method": "newscatcher", "title": a.get("title") or "", "text": text[:12000],
            "published": (a.get("published_date") or "")[:10] or None}


def fetch_scrapingbee(url):
    key = os.environ.get("SCRAPINGBEE_KEY")
    if not key:
        return None
    q = urllib.parse.urlencode({"api_key": key, "url": re.sub(r"#part-\d+$", "", url), "render_js": "true"})
    r = http_text(f"https://app.scrapingbee.com/api/v1/?{q}", {"Accept": "text/html"}, 90)
    if not r or not (200 <= r[0] < 300):
        return None
    title, text = html_to_text(r[2], whole_page=True)  # keep tables and listings: registries and JS pages
    if len(text) < 300:
        return None
    return {"url": url, "ok": True, "method": "scrapingbee", "title": title, "text": text[:20000], "published": html_date(r[2])}


def fetch_jina(url):
    r = http_text(f"https://r.jina.ai/{url}", {"Accept": "text/plain"}, 45)
    if not r or not (200 <= r[0] < 300):
        return None
    text = r[2].strip()
    title = re.search(r"^Title:\s*(.+)$", text, re.M)
    published = re.search(r"^Published Time:\s*(\d{4}-\d{2}-\d{2})", text, re.M)
    body = re.sub(r"^(Title|URL Source|Published Time|Markdown Content):.*$", "", text, flags=re.M).strip()
    if len(body) < 300:
        return None
    return {"url": url, "ok": True, "method": "jina", "title": title.group(1) if title else "", "text": body[:12000],
            "published": published.group(1) if published else None}


def fetch_exa_contents(url):
    key = os.environ.get("EXA_KEY")
    if not key:
        return None
    s, d = http_json("POST", "https://api.exa.ai/contents", {"Authorization": f"Bearer {key}"},
                     {"urls": [url], "text": {"maxCharacters": 12000}}, 40)
    r = (d.get("results") or [None])[0] if s == 200 else None
    if not r or len(r.get("text") or "") < 200:
        return None
    return {"url": url, "ok": True, "method": "exa", "title": r.get("title") or "", "text": r["text"][:12000],
            "published": (r.get("publishedDate") or "")[:10] or None}


FETCHERS = {"newscatcher": fetch_newscatcher, "scrapingbee": fetch_scrapingbee, "jina": fetch_jina}


def get_page(pages, url):
    cached = pages.map.get(url)
    if cached and cached.get("ok"):
        return cached
    if OFFLINE:
        if cached is None:
            pages.misses += 1
        return cached or none(url)
    e = None
    if url.startswith("http"):
        for fetch in (fetch_direct, fetch_newscatcher, fetch_scrapingbee, fetch_jina, fetch_exa_contents):
            e = fetch(url)
            if e:
                break
    e = e or none(url)
    if e["ok"] and not e.get("published"):
        nc = fetch_newscatcher(url)
        if nc and nc.get("published"):
            e = {**e, "published": nc["published"]}
    pages.put(url, e)
    return e


def entity_at(t, row, text):
    """Where the text first mentions the row's entity (first key field that isn't a date), or -1; 0 if no such field."""
    lower = text.lower()
    for k in t["keyFields"]:
        v = js_str(row.get(k) if row.get(k) is not None else "").lower().strip()
        if len(v) < 3 or re.match(r"^\d{4}-\d{2}", v):
            continue
        return lower.find(v[:40])
    return 0


def get_row_page(pages, t, row):
    """The page for one row, re-read through the other fetchers when the first text is thin or never names the entity.
    An alternative wins when it names the entity and, if the first text already did, is at least 1.5x longer."""
    url = js_str(row.get("source_url") if row.get("source_url") is not None else "")
    ev = get_page(pages, url)
    named = ev["ok"] and entity_at(t, row, ev["text"]) >= 0
    if not url.startswith("http") or (named and len(ev["text"]) >= 2000):
        return ev
    for tag, fetch in FETCHERS.items():
        if ev["method"] == tag:
            continue
        key = f"{url}|{tag}"
        alt = pages.map.get(key)
        if alt is None:
            if OFFLINE:
                pages.misses += 1
                continue
            alt = fetch(url) or none(url)
            pages.put(key, alt)
        if alt["ok"] and entity_at(t, row, alt["text"]) >= 0 and (not named or len(alt["text"]) >= 1.5 * len(ev["text"])):
            return {**alt, "url": url, "published": alt["published"] if alt.get("published") is not None else ev.get("published")}
    return ev


def evidence_window(t, row, text):
    """The 7,000 characters the judge sees: the start, or for long pages the stretch around the first mention of a key value."""
    if len(text) <= 7000:
        return text
    lower = text.lower()
    for k in t["keyFields"]:
        v = js_str(row.get(k) if row.get(k) is not None else "").lower().strip()
        if len(v) < 3:
            continue
        i = lower.find(v[:40])
        if i >= 0:
            start = max(0, i - 3000)
            return ("…" if start > 0 else "") + text[start:start + 7000]
    return text[:7000]


# ---------------------------------------------------------------- the row judge
def judge_system(today):
    return f"""You verify rows of a news dataset against the source each row cites. Today is {today}.
Decide two things from the EVIDENCE text (not from memory):
1. qualifies: does the event in this row meet the task's criteria (entity type, thresholds, place) AND did it happen or get announced inside the task's date window? Use the evidence's dates. Allow 2 days of reporting lag at the window edges. Wrong-category rows (e.g. a non-tech company in a tech task, a magnitude 5.8 quake in a 6.0+ task, an old event re-mentioned) do not qualify.
2. supported: does the evidence report this specific event?
   - "yes": the evidence reports the event and the row's main fields.
   - "partial": the evidence reports the event but some fields are missing or differ.
   - "no": the evidence does not report this event.
   - "unverifiable": no evidence text was available.
   If supported is "unverifiable", set qualifies to false.
If the task states no date window (a list of entities rather than events), ignore timing and judge only the criteria.
Dates: use the PUBLISHED date when given, else dates in the text. If neither gives a date, do not fail the row for that alone: accept the row's event_date when the text is consistent with a recent event.
Also return:
- wrong_fields: names of row fields the evidence contradicts (not merely missing).
- canonical: for each KEY FIELD listed, the canonical value: the entity's common English name without legal suffixes (e.g. "Alphabet Inc." -> "Google" if the event is about Google; "Volkswagen AG" -> "Volkswagen"), dates as YYYY-MM-DD.
Reply with JSON only: {{"qualifies": bool, "supported": "yes"|"partial"|"no"|"unverifiable", "wrong_fields": [..], "canonical": {{..}}, "reason": "<= 20 words"}}"""


class Verdicts:
    def __init__(self, path):
        self.path = path
        self.map = {x["key"]: x["judgment"] for x in read_jsonl(path)}
        self.misses = 0
        self.spend = 0.0

    def put(self, key, j):
        with LOCK:
            self.map[key] = j
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "judgment": j}, ensure_ascii=False) + "\n")


def row_key(t, row, ev):
    return sha16(f"{t['id']}|{js_json(row)}|{sha16(ev['text'] + (ev.get('published') or ''))}|v2")


def judge_user(t, row, ev):
    if ev["ok"]:
        body = f"TITLE: {ev['title']}\nPUBLISHED: {ev['published'] if ev.get('published') is not None else 'unknown'}\n{evidence_window(t, row, ev['text'])}"
        head = f"{ev['method']} fetch of {ev['url']}"
    else:
        body, head = "(no text could be retrieved)", "unavailable"
    return f"TASK: {t['task']}\nKEY FIELDS: {', '.join(t['keyFields'])}\nROW: {js_json(row)}\nEVIDENCE ({head}):\n{body}"


def judge_row(verdicts, model, t, row, ev, cache=True):
    """The judge's verdict on one row, from the cache when present. A failed call scores the row invalid."""
    key = row_key(t, row, ev)
    if cache and key in verdicts.map:
        return verdicts.map[key]
    if OFFLINE:
        verdicts.misses += 1
        return {"qualifies": False, "supported": "unverifiable", "wrong_fields": [], "canonical": {}, "reason": "not in cache (offline)"}
    j, cost = ask_json(model, judge_system(WINDOW[1]), judge_user(t, row, ev), 2000)
    with LOCK:
        verdicts.spend += cost
    if not isinstance(j, dict):
        return {"qualifies": False, "supported": "unverifiable", "wrong_fields": [], "canonical": {}, "reason": "judge failed"}
    j.setdefault("wrong_fields", [])
    j.setdefault("canonical", {})
    j["wrong_fields"] = j["wrong_fields"] or []
    j["canonical"] = j["canonical"] or {}
    if cache:
        verdicts.put(key, j)
    return j


def is_valid(j):
    return bool(j.get("qualifies")) and j.get("supported") in ("yes", "partial")


# ---------------------------------------------------------------- events
_UNDEF = object()


def cluster(t, rows):
    """Number the events: valid rows with the same canonical non-date key fields, dates within 3 days."""
    date_keyed = "event_date" in t["keyFields"]
    text_keys = [k for k in t["keyFields"] if k != "event_date"]
    groups = {}
    for r in rows:
        if not r["valid"]:
            continue
        canon = r["j"].get("canonical") or {}
        k = "|".join(norm(canon.get(f) if canon.get(f) is not None else r["row"].get(f)) for f in text_keys)
        groups.setdefault(k, []).append(r)
    nxt = 0
    for g in groups.values():
        if not date_keyed:
            for r in g:
                r["event"] = nxt
            nxt += 1
            continue
        last = ""
        for r in sorted(g, key=lambda x: js_str(x["row"]["event_date"]) if "event_date" in x["row"] else "undefined"):
            canon = r["j"].get("canonical") or {}
            v = canon.get("event_date")
            if v is None:
                v = r["row"]["event_date"] if "event_date" in r["row"] else _UNDEF
            d = "undefined" if v is _UNDEF else js_str(v)
            if not last:
                nxt += 1
            else:
                a, b = parse_ts(d), parse_ts(last)
                if a is not None and b is not None and abs(a - b) > 3 * 86400:
                    nxt += 1
            r["event"] = nxt
            last = d
        nxt += 1
    return nxt


# ---------------------------------------------------------------- main
def main():
    global OFFLINE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--tasks", help="comma-separated task ids (default: all)")
    ap.add_argument("--judge", default=JUDGE, help=f"OpenRouter model id (default {JUDGE})")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--offline", action="store_true", help="no network calls: judge from the cache only")
    a = ap.parse_args()
    OFFLINE = a.offline
    if not OFFLINE and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("OPENROUTER_API_KEY is not set (or use --offline to re-score from the cache)")
    rd = run_dir(a.run)
    res = rd / "results"
    if not res.is_dir():
        raise SystemExit(f"{res} missing: run run.py --run {a.run} first")
    (rd / "cache").mkdir(exist_ok=True)
    (rd / "judged").mkdir(exist_ok=True)
    pages = Pages(rd / "cache" / "evidence.jsonl")
    verdicts = Verdicts(rd / "cache" / f"judgments-{model_tag(a.judge)}.jsonl")
    tasks = select_tasks(a.tasks)
    systems = [s for s in SYSTEMS if (res / s).is_dir()]

    jobs, scored = [], {t["id"]: [] for t in tasks}
    for t in tasks:
        for s in systems:
            f = res / s / f"{t['id']}.json"
            if f.exists():
                for i, row in enumerate(json.loads(f.read_text(encoding="utf-8")).get("rows") or []):
                    jobs.append((t, s, i, row))
    print(f"{len(jobs)} rows to judge across {len(systems)} systems x {len(tasks)} tasks (judge {a.judge})", flush=True)

    def work(job):
        t, s, i, row = job
        ev = get_row_page(pages, t, row)
        j = judge_row(verdicts, a.judge, t, row, ev)
        return t["id"], {"system": s, "idx": i, "row": row, "evidence": ev["method"], "valid": is_valid(j), "event": None, "j": j}

    with cf.ThreadPoolExecutor(max_workers=a.concurrency) as ex:
        for n, (tid, rec) in enumerate(ex.map(work, jobs), start=1):
            scored[tid].append(rec)
            if n % 200 == 0:
                print(f"  {n} rows, judge ${verdicts.spend:.2f}", flush=True)

    ran = {t["id"] for t, _, _, _ in jobs} | {t["id"] for t in tasks if any((res / s / f"{t['id']}.json").exists() for s in systems)}
    for t in tasks:
        if t["id"] not in ran:
            continue  # no system ran this task in this run
        rows = scored[t["id"]]
        total = cluster(t, rows)
        doc = {"task": t["id"], "judge": a.judge, "totalEvents": total, "rows": rows}
        (rd / "judged" / f"{t['id']}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"judged {len(jobs)} rows; judge spend this pass ${verdicts.spend:.2f}")
    if OFFLINE:
        print(f"offline: {verdicts.misses} rows had no cached verdict (scored invalid), {pages.misses} page lookups missed the cache")
    return 0


if __name__ == "__main__":
    sys.exit(main())
