# A1: building event datasets

**Ask a research agent for every event of a kind in a period, as a table with a source for each row. How much of
what happened does it find, and how much of what it returns is right?**

A buyer's request looks like this: every US plant closure in the last month, every crypto hack, every Phase 3
readout. A1 sends 35 such tasks, frozen in advance, to six configurations from three providers. Each returns up to
50 rows. Every row is checked against the page it cites, rows about the same real-world event are merged, and each
system is scored on how many distinct, valid events it found (recall) and how many of its rows are distinct and valid
(precision).

This folder holds the method and the code to run the benchmark yourself. The results of each published run are in
[`results/`](results/), one folder per run date.

## Why distinct precision and pooled recall

- **A repeat is a miss.** Every system is told to return "one row per distinct qualifying event". A table that lists
  the same bankruptcy three times has one useful row, not three, so precision counts distinct valid events per row.
  The view where a repeat counts as correct is reported beside it.
- **Recall is pooled.** Nobody has the true list of every qualifying event, so a task's pool is every distinct valid
  event any system found. Every system is scored against the same pool. True recall is lower for everyone.
- **The headline is F1** of the two, computed per task and averaged over tasks, so every task counts the same.

## Run the benchmark

Run every command from this folder. The scripts use Python's standard library only (Python 3.11 or newer). Copy
`.env.example` (at the repository root) to `.env`, fill in the keys you have, and load it into your shell. A system
whose key is missing is skipped. A1 reads two more variables, both optional: `NC_AGENT_KEY` for NewsCatcher's
Agent API (when empty, `NC_KEY` is used), and `SCRAPINGBEE_KEY`, which lets the page fetcher render pages a plain
fetch can't read. `queries.json` is frozen: write a new set, with a new window, for each new run.

```bash
python3 run.py --run 2026-11-24
```

```bash
python3 judge.py --run 2026-11-24
```

```bash
python3 merge.py --run 2026-11-24
```

```bash
python3 score.py --run 2026-11-24 > runs/2026-11-24/scores.md
```

```bash
python3 export.py --run 2026-11-24
```

What each step does:
1. **`run.py`** sends every task to every system, polls until each run finishes, and saves the rows, cost and run
   time. `--rows 100` raises the cap from 50 to 100 for a second phase; give it its own run id.
2. **`judge.py`** fetches the page each row cites and asks the judge whether the row qualifies and whether the page
   supports it. It then groups valid rows with the same canonical key fields into events.
3. **`merge.py`** merges events that are the same real-world event under different wording, one candidate pair per
   judge call.
4. **`score.py`** prints the tables, with paired bootstrap intervals over tasks.
5. **`export.py`** writes the flat tables described in [DATA.md](DATA.md).

Optional: **`audit.py`** re-judges a seeded 10% of each system's rows with a second model and reports the
agreement, so you can see whether the choice of judge moves any system.

`judge.py` and `merge.py` cache every page and verdict in `runs/<run>/cache/`. With `--offline` they re-score a
run from that cache without calling anything.

**Cost and time for one run at 50 rows** (list prices at the first run):
- NewsCatcher: $35 (Fast), $105 (Standard), $210 (Max);
- Exa agent: about $31; Exa Websets: about $36 plus enrichment, which its API did not report;
- Parallel FindAll: about $226;
- judge: about $67 covered the rows and event merges of our first run's two phases (about 14,000 rows and 22,000
  merge checks);
- time: a few hours. One run takes from about 3 minutes (Exa agent) to about 50 (NewsCatcher Max); on plans that cap concurrent runs, runs also wait for a slot.

## How the scores work

- **Valid row:** it qualifies (the right kind of event, meets the thresholds and place, inside the window) and the
  cited page supports it.
- **Precision (headline):** distinct valid events ÷ rows returned. A repeat, an invalid row and an unreadable source
  all count as misses.
- **Pooled recall:** distinct valid events the system found ÷ events in the task's pool.
- **F1:** the harmonic mean of the two. **Macro** averages per-task scores (the headline); **micro** sums over
  tasks first.
- **Differences between two systems** are paired over tasks, with 95% bootstrap intervals; wins and losses are
  tasks where F1 differs by more than 0.02.
- **Cost:** list price; see [SYSTEMS.md](SYSTEMS.md). **Time:** run time, without time queued for a slot.

[METHOD.md](METHOD.md) has the full method.

## What's in this folder

| Path | What |
|---|---|
| `results/` | one folder per published run: README with the numbers, scores, summary tables, manifest |
| `queries.json` | the 35 frozen tasks: group, task sentence, typed fields, key fields, plus the shared window and the instruction line every system receives |
| `SYSTEMS.md` | every system's endpoint, parameters, how the fields were passed, and price |
| `METHOD.md` | the full method |
| `run.py`, `judge.py`, `merge.py`, `score.py`, `export.py` | the pipeline |
| `audit.py` | the second-judge audit |
| `common.py`, `metrics.py` | shared helpers and the metric definitions |
| `DATA.md` | the columns of the tables `export.py` writes |

## Limitations

- **One LLM judge** (Gemini 3.8 Flash, temperature 0) decides validity and merges. Re-judging can differ slightly,
  so keep your cache: it makes your scores exactly reproducible. `audit.py` measures how much a second judge would
  change.
- **Pooled recall counts only events some system found.**
- **Repeats are decided by the same merge step that builds the pool.** A missed merge hides a repeat; a wrong merge
  invents one.
- **One attempt per task and system.** Agents vary from run to run; a single run of one task can swing a lot.
- **NewsCatcher wrote the tasks** for an internal benchmark of its own agent; see METHOD.md.

## Sharing a run

Exa's terms restrict redistributing its output. So only the `--public` cut of a run is ever published: it drops
Exa's rows, Exa's per-task metrics and events only Exa found, and no table holds page text. Publishing is one script,
`scripts/publish_run.py` at the repository root, described in [AGENTS.md](../../AGENTS.md). Published runs live in
[`results/`](results/), one folder per run date, never edited afterwards.

## License

The code is under the MIT license (see [LICENSE](../../LICENSE) at the repository root).
