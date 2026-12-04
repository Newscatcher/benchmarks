"""Audit the row judge with a second model: re-judge a seeded random share of each system's rows, blind to the first
verdict, with exactly the page text the first judge saw, and report how often the two agree.

    python3 audit.py --run <run> [--judge2 anthropic/claude-opus-5.5] [--frac 0.1] [--seed 11]

Writes runs/<run>/audit-<model>.jsonl (resumable) and prints a Markdown report: agreement and Cohen's kappa per
system, the rows each judge accepts that the other rejects, and precision (valid rows ÷ rows) as the second judge
would score it, with a 95% interval. If the second judge's precision moves every system by about the same amount,
the choice of judge does not change the ranking. Key: OPENROUTER_API_KEY.
"""
import argparse
import json
import os
import random
import sys
from collections import Counter

import judge
from common import SYSTEMS, TASK, TASKS, model_tag, read_jsonl, run_dir


def kappa(rows):
    n = len(rows)
    if not n:
        return float("nan")
    po = sum(r["v1"] == r["v2"] for r in rows) / n
    p1 = sum(r["v1"] for r in rows) / n
    p2 = sum(r["v2"] for r in rows) / n
    pe = p1 * p2 + (1 - p1) * (1 - p2)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def estimate(sample, p_full):
    """Precision as the second judge would score all rows: the first judge's full-data rate, corrected by the
    sample's rates of kept and rescued rows."""
    a = [r for r in sample if r["v1"]]
    b = [r for r in sample if not r["v1"]]
    keep = sum(r["v2"] for r in a) / len(a) if a else 1.0
    rescue = sum(r["v2"] for r in b) / len(b) if b else 0.0
    return p_full * keep + (1 - p_full) * rescue


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--judge2", default="anthropic/claude-opus-5.5")
    ap.add_argument("--frac", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=11)
    a = ap.parse_args()
    rd = run_dir(a.run)
    jdir = rd / "judged"
    if not jdir.is_dir():
        raise SystemExit(f"{jdir} missing: run judge.py --run {a.run} first")
    out = rd / f"audit-{model_tag(a.judge2)}.jsonl"
    done = {(o["task"], o["system"], o["idx"]) for o in read_jsonl(out)}

    rows = []
    for t in TASKS:
        f = jdir / f"{t['id']}.json"
        if f.exists():
            rows += [{"idx": k, **r, "task": t["id"]} for k, r in enumerate(json.loads(f.read_text(encoding="utf-8"))["rows"])]
    rng = random.Random(a.seed)
    sample = []
    for s in SYSTEMS:
        mine = [r for r in rows if r["system"] == s]
        rng.shuffle(mine)
        sample += mine[:max(1, round(len(mine) * a.frac))] if mine else []
    todo = [r for r in sample if (r["task"], r["system"], r["idx"]) not in done]
    print(f"<!-- second judge {a.judge2}: {len(sample)} sampled rows of {len(rows)}, {len(todo)} to judge -->", file=sys.stderr)
    if todo and not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("OPENROUTER_API_KEY is not set")
    pages = judge.Pages(rd / "cache" / "evidence.jsonl")
    scratch = judge.Verdicts(rd / "cache" / "unused.jsonl")
    for n, r in enumerate(todo, start=1):
        t = TASK[r["task"]]
        ev = judge.get_row_page(pages, t, r["row"])
        j2 = judge.judge_row(scratch, a.judge2, t, r["row"], ev, cache=False)
        rec = {"task": r["task"], "system": r["system"], "idx": r["idx"], "v1": r["valid"], "q1": r["j"].get("qualifies"),
               "s1": r["j"].get("supported"), "reason1": r["j"].get("reason"), "v2": judge.is_valid(j2),
               "q2": j2.get("qualifies"), "s2": j2.get("supported"), "reason2": j2.get("reason")}
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if n % 100 == 0:
            print(f"  {n} rows", file=sys.stderr, flush=True)

    res = read_jsonl(out)
    print(f"# A1 judge audit, run {a.run}: {a.judge2} re-judges {len(res)} rows\n")
    print("| System | Rows | Agree | Kappa | First valid, second invalid | First invalid, second valid | Precision, first judge (all rows) | Precision, second judge (estimate, 95% interval) |")
    print("|---|---|---|---|---|---|---|---|")
    for s in SYSTEMS:
        m = [r for r in res if r["system"] == s]
        if not m:
            continue
        allr = [r for r in rows if r["system"] == s]
        p_full = sum(r["valid"] for r in allr) / len(allr) if allr else 0.0
        e = estimate(m, p_full)
        boots = sorted(estimate([rng.choice(m) for _ in m], p_full) for _ in range(5000))
        print(f"| {s} | {len(m)} | {sum(r['v1'] == r['v2'] for r in m) / len(m):.0%} | {kappa(m):.2f} | "
              f"{sum(r['v1'] and not r['v2'] for r in m)} | {sum(r['v2'] and not r['v1'] for r in m)} | {p_full:.2f} | "
              f"{e:.2f} [{boots[125]:.2f}, {boots[4874]:.2f}] |")
    print(f"\nAll systems: agreement {sum(r['v1'] == r['v2'] for r in res) / len(res):.1%}, kappa {kappa(res):.2f}.")
    why = Counter()
    for r in res:
        if r["v1"] != r["v2"]:
            side = "second judge stricter" if r["v1"] else "first judge stricter"
            stricter = r["s2"] if r["v1"] else r["s1"]
            why[f"{side}: " + ("page doesn't support it" if stricter in ("no", "unverifiable") else "doesn't qualify (criteria or window)")] += 1
    if why:
        print("\nWhere they disagree:\n")
        for k, v in why.most_common():
            print(f"- {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
