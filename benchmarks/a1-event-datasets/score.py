"""Print the scores of one run as Markdown: the headline, paired differences with 95% intervals, task groups, what a
buyer gets per row, and cost and time. Every figure is aggregated over tasks; per-task numbers are in export.py's
tables.

    python3 score.py --run <run> [--reference nc_standard] > runs/<run>/scores.md

Differences are paired over tasks: resample the tasks with replacement 10,000 times and take the 2.5th and 97.5th
percentiles of the mean F1 difference. An interval that excludes zero is a difference at 95%; one that crosses zero
is a tie. Wins and losses are tasks where F1 differs by more than 0.02.
"""
import argparse
import random
import statistics
import sys

from common import JUDGE, NAME, SYSTEMS, TASK
from metrics import load, summary

GROUPS = ["Corporate", "Tech and AI", "Security", "Regulation and policy", "World"]


def pct(x):
    return f"{x:.0%}"


def money(x, d=2):
    return "–" if x is None else f"${x:,.{d}f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--reference", default="nc_standard", help="system every other system is compared with")
    a = ap.parse_args()
    per, docs, meta = load(a.run)
    systems = [s for s in SYSTEMS if s in per]
    sm = {s: summary(per[s]) for s in systems}
    order = sorted(systems, key=lambda s: -sm[s]["macro_f1"])
    tasks = sorted(docs)
    pools = [docs[t]["totalEvents"] for t in tasks]
    cap = int(meta.get("rows", 50))
    judges = sorted({docs[t].get("judge") or JUDGE for t in tasks})
    mjudges = sorted({docs[t].get("mergeJudge") or JUDGE for t in tasks})
    o = print

    o(f"# A1 scores, run {a.run}\n")
    o(f"- **Tasks:** {len(tasks)}; window {meta.get('window', ['?', '?'])[0]} to {meta.get('window', ['?', '?'])[1]}; "
      f"up to {cap} rows per system and task.")
    o(f"- **Judge:** {', '.join(judges)} for rows; {', '.join(mjudges)} for event merges.")
    o(f"- **Pool:** {sum(pools):,} distinct valid events; per task median {statistics.median(pools):.0f}, range "
      f"{min(pools)}–{max(pools)}; {sum(p > cap for p in pools)} tasks hold more events than the {cap}-row cap.")
    uneven = {s: sm[s]["tasks"] for s in systems if sm[s]["tasks"] != len(tasks)}
    if uneven:
        o(f"- **Not every system ran every task:** " + ", ".join(f"{s} {n}" for s, n in uneven.items()) + ".")

    o("\n## Headline (macro: per task, then averaged)\n")
    o("Precision is distinct precision: distinct valid events ÷ rows returned, so a repeated event, an invalid row and "
      "an unreadable source all count as misses. Recall is pooled. The last two columns count a repeat as correct.\n")
    o("| System | F1 | Precision | Pooled recall | Distinct valid events | Share of the pool | $ per distinct valid event | Median minutes | F1, repeats as correct | Precision, repeats as correct |")
    o("|---|---|---|---|---|---|---|---|---|---|")
    for s in order:
        x = sm[s]
        o(f"| {s} | {x['macro_f1']:.2f} | {x['macro_p']:.2f} | {x['macro_r']:.2f} | {x['events']:,} | "
          f"{pct(x['events'] / x['pool']) if x['pool'] else '–'} | {money(x['cost_per_event'], 3)} | {x['median_minutes']:.0f} | "
          f"{x['macro_f1_rows']:.2f} | {x['macro_p_rows']:.2f} |")
    o("\n**Micro (totals over all tasks first, so large tasks weigh more):**\n")
    o("| System | F1 | Precision | Pooled recall |")
    o("|---|---|---|---|")
    for s in order:
        x = sm[s]
        o(f"| {s} | {x['micro_f1']:.2f} | {x['micro_p']:.2f} | {x['micro_r']:.2f} |")

    ref = a.reference
    if ref in per:
        rng = random.Random(7)
        o(f"\n## Against {ref} (paired over tasks, 95% bootstrap interval)\n")
        o(f"| System | Mean F1 difference | Interval | Verdict | Tasks won / tied / lost (margin 0.02) |")
        o("|---|---|---|---|---|")
        for s in order:
            if s == ref:
                continue
            common = [t for t in tasks if t in per[s] and t in per[ref]]
            if not common:
                continue
            diffs = [per[s][t]["f1"] - per[ref][t]["f1"] for t in common]
            boots = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(10000))
            lo, hi = boots[250], boots[9749]
            verdict = "ahead" if lo > 0 else "behind" if hi < 0 else "tie"
            w, l = sum(d > 0.02 for d in diffs), sum(d < -0.02 for d in diffs)
            o(f"| {s} − {ref} | {statistics.mean(diffs):+.2f} | [{lo:+.2f}, {hi:+.2f}] | {verdict} | {w} / {len(diffs) - w - l} / {l} |")

    o("\n## By task group (macro F1)\n")
    o("| Group (tasks) | " + " | ".join(order) + " |")
    o("|---|" + "---|" * len(order))
    for g in GROUPS:
        gt = [t for t in tasks if TASK[t]["group"] == g]
        if not gt:
            continue
        cells = []
        for s in order:
            v = [per[s][t]["f1"] for t in gt if t in per[s]]
            cells.append(f"{statistics.mean(v):.2f}" if v else "–")
        o(f"| {g} ({len(gt)}) | " + " | ".join(cells) + " |")

    o("\n## What a buyer gets per row\n")
    o("| System | Rows returned | Valid rows | Distinct valid events | Repeat rows (valid, event already listed) | Valid rows with every field right | Rows with no readable source | Runs that hit the cap | Failed runs |")
    o("|---|---|---|---|---|---|---|---|---|")
    for s in order:
        x = sm[s]
        o(f"| {s} | {x['rows']:,} | {x['valid']:,} | {x['events']:,} | {x['repeats']:,} | "
          f"{pct(x['fields_right'] / x['valid']) if x['valid'] else '–'} | {x['unreadable']:,} | {x['capped']} of {x['tasks']} | {x['failed']} |")

    o("\n## Cost and time (list price)\n")
    o("| System | Spend | $ per task | $ per distinct valid event | Median minutes | 90th percentile minutes |")
    o("|---|---|---|---|---|---|")
    for s in order:
        x = sm[s]
        o(f"| {s} | {money(x['cost'])} | {money(x['cost'] / x['tasks'])} | {money(x['cost_per_event'], 3)} | "
          f"{x['median_minutes']:.1f} | {x['p90_minutes']:.1f} |")
    o("\nMinutes are run time; time spent queued for a slot is excluded. See SYSTEMS.md for how each cost is computed.")
    o("\n" + "; ".join(f"`{s}` = {NAME[s]}" for s in order) + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
