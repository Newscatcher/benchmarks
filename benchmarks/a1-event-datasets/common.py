"""Shared helpers for the A1 pipeline: tasks, paths, HTTP, the judge-model call, and the text helpers every step uses.

Standard library only (Python 3.11+). Keys come from the environment and are never printed or saved.
"""
import hashlib
import json
import os
import random
import re
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUERIES = json.loads((HERE / "queries.json").read_text(encoding="utf-8"))
TASKS = QUERIES["tasks"]
TASK = {t["id"]: t for t in TASKS}
WINDOW = QUERIES["window"]  # [start, end], ISO dates, the same for every task

# Every configuration, in report order. Exa's ids start with "exa_": export.py --public and scripts/publish_run.py
# rely on that prefix to keep Exa's rows out of anything published.
SYSTEMS = ["nc_max", "nc_standard", "nc_fast", "exa_agent", "exa_websets", "parallel_findall"]
NAME = {"nc_max": "NewsCatcher Max", "nc_standard": "NewsCatcher Standard", "nc_fast": "NewsCatcher Fast",
        "exa_agent": "Exa agent", "exa_websets": "Exa Websets", "parallel_findall": "Parallel FindAll"}
JUDGE = "google/gemini-3.8-flash"  # the default judge for rows and event merges
SECRET_VARS = ("NC_AGENT_KEY", "NC_KEY", "EXA_KEY", "PARALLEL_KEY", "OPENROUTER_API_KEY", "SCRAPINGBEE_KEY")


def run_dir(run: str) -> Path:
    return HERE / "runs" / run


def select_tasks(arg: str | None) -> list[dict]:
    if not arg:
        return TASKS
    ids = arg.split(",")
    unknown = [i for i in ids if i not in TASK]
    if unknown:
        raise SystemExit(f"unknown task ids: {unknown}")
    return [TASK[i] for i in ids]


def model_tag(model: str) -> str:
    return re.sub(r"\W", "_", model)


# ---------------------------------------------------------------- text as JavaScript writes it
# The scorer began as TypeScript. Cache keys and judge prompts embed rows the way JSON.stringify and String() write
# them, so a cache built by either version works with the other.
def _js(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return int(v)
    if isinstance(v, dict):
        return {k: _js(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_js(x) for x in v]
    return v


def js_json(v) -> str:
    """JSON.stringify(v): no spaces, non-ASCII kept, whole numbers without '.0'."""
    return json.dumps(_js(v), ensure_ascii=False, separators=(",", ":"))


def js_str(v) -> str:
    """String(v) for the value types a row holds."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e21 else repr(v)
    if isinstance(v, list):
        return ",".join("" if x is None else js_str(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return str(v)


def js_slice(s: str, n: int) -> str:
    """s.slice(0, n) as JavaScript counts length: in UTF-16 code units (an emoji counts 2)."""
    b = s.encode("utf-16-le", "surrogatepass")
    return s if len(b) <= 2 * n else b[:2 * n].decode("utf-16-le", "surrogatepass")


def sha16(s: str) -> str:
    """First 16 hex digits of SHA-1 over UTF-8, with a lone surrogate written as U+FFFD (as Node.js does)."""
    return hashlib.sha1(re.sub("[\ud800-\udfff]", "\ufffd", s).encode("utf-8")).hexdigest()[:16]


_LEGAL = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|plc|ag|se|sa|gmbh|nv|bv|holdings?|group)\b", re.A)
_LEGAL_MERGE = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|plc|ag|se|sa|gmbh|nv|bv|holdings?|group|the|and|of|de|la|el)\b", re.A)


def norm(s, legal=_LEGAL) -> str:
    """Lower case, accents and legal suffixes removed, punctuation to spaces."""
    t = "" if s is None else js_str(s)
    t = unicodedata.normalize("NFKD", t.lower())
    t = re.sub("[̀-ͯ]", "", t)
    t = legal.sub(" ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def norm_merge(s) -> str:
    return norm(s, _LEGAL_MERGE)


def parse_ts(s) -> float | None:
    """Seconds since the epoch for an ISO date (midnight UTC) or timestamp (UTC when no zone is given), or None."""
    t = "" if s is None else js_str(s).strip()
    if not t:
        return None
    try:
        x = datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (x if x.tzinfo else x.replace(tzinfo=timezone.utc)).timestamp()


def parse_day(s) -> date | None:
    """A calendar date from an ISO date or timestamp, or None."""
    t = "" if s is None else js_str(s).strip()
    if not t:
        return None
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(t[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- HTTP
def redact(s) -> str:
    s = str(s)
    for name in SECRET_VARS:
        k = os.environ.get(name)
        if k:
            s = s.replace(k, "<key>")
    return s


def http_json(method: str, url: str, headers: dict, body=None, timeout: float = 120):
    """(status, parsed JSON) or (None, {"error": ...}) on a network error. Error bodies are redacted."""
    h = {"User-Agent": "newscatcher-benchmarks/a1", "Accept": "application/json", **headers}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, data=data, headers=h), timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": redact(e.read().decode("utf-8", "replace"))[:800]}
    except Exception as e:  # network errors, timeouts, bad JSON
        return None, {"error": redact(f"{type(e).__name__}: {e}")[:300]}


def http_text(url: str, headers: dict, timeout: float):
    """(status, content type, text) for a page, or None on any failure."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            ctype = r.headers.get("content-type") or ""
            charset = r.headers.get_content_charset() or "utf-8"
            return r.status, ctype, r.read().decode(charset, "replace")
    except Exception:
        return None


# ---------------------------------------------------------------- the judge model
def ask_json(model: str, system: str, user: str, max_tokens: int, timeout: float = 120):
    """One judge call through OpenRouter at temperature 0. Returns (parsed JSON object, cost in $) or (None, 0)
    after 8 attempts with backoff up to a minute."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise SystemExit("OPENROUTER_API_KEY is not set")
    body = {"model": model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    for attempt in range(8):
        status, data = http_json("POST", "https://openrouter.ai/api/v1/chat/completions",
                                 {"Authorization": f"Bearer {key}"}, body, timeout)
        try:
            raw = data["choices"][0]["message"]["content"] or ""
            return json.loads(raw[raw.index("{"): raw.rindex("}") + 1]), float((data.get("usage") or {}).get("cost") or 0)
        except (KeyError, IndexError, TypeError, ValueError):
            time.sleep(min(60, 2 * 2 ** attempt) + random.random())
    return None, 0.0


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
