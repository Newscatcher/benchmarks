# A1 method

## The question

*Ask an agent for every event of a kind in a period, as a table with a source for each row. Does it find what
happened (completeness), and is each row a real, qualifying event that its source supports, and not a repeat
(correctness)?*

S1 and S2 score search results: a ranked list of articles. A1 scores the finished dataset a research agent hands
back, the way a buyer would use it.

## Tasks

**35 tasks, frozen before any system was called:** 2026-11-24 13:32 CET. The sha256 of `queries.json` is
`237da740dede26a17462c4f3268b155ca69ae3efd3cbe4ec906cce168b622dff`.

| Group | Tasks | Example |
|---|---|---|
| Corporate | 11 | "Companies that filed for bankruptcy (Chapter 11 or the local equivalent) between 2026-10-25 and 2026-11-24." Key: company |
| Tech and AI | 8 | smartphone launches, AI copyright lawsuits |
| Security | 2 | "Hacks or exploits of crypto exchanges or DeFi protocols reported between 2026-10-25 and 2026-11-24." Key: platform |
| Regulation and policy | 7 | "Phase 3 clinical trial results announced by drug companies ..." Key: drug |
| World | 7 | wildfire evacuations, orbital launches |

- **Each task has** one sentence saying what counts, typed fields (for example company, country,
  liabilities_usd_millions), the **key fields** that identify one event (for example company), plus `event_date` and
  `source_url`.
- **One window for every task:** 2026-10-25 to 2026-11-24, the 30 days before the run.
- **Where the tasks come from:** NewsCatcher wrote them for an internal benchmark of its own research agent and used
  them to compare that agent's settings before this suite existed. For A1 their dates were moved to the new window,
  so the events are new; the wording is otherwise unchanged. This is a possible advantage for NewsCatcher and is
  listed under weaknesses.

## What every system receives

The task sentence, then this line, word for word (`prompt_suffix` in `queries.json`):

> Return up to 50 rows, one per distinct qualifying event, as many as you can verify. Each row must cite a source
> URL that reports it. Do not include events outside the date window or that miss the criteria.

plus the task's fields, in the form each API takes ([SYSTEMS.md](SYSTEMS.md)). With `--rows 100` the line says
"up to 100 rows". Parallel FindAll is the exception: its ingest step turns the task sentence alone into match
conditions, and the row cap is its `match_limit`. Every system is told "one per distinct qualifying event", so counting repeats against it is fair.

## Systems

Six configurations from three providers, each through its public API with its documented defaults, or the setting
its documentation recommends for this kind of job. No task is tuned per vendor. Details and prices:
[SYSTEMS.md](SYSTEMS.md).

| System | Product |
|---|---|
| `nc_fast`, `nc_standard`, `nc_max` | NewsCatcher Agent API, its three modes |
| `exa_agent` | Exa agent, `effort: auto` |
| `exa_websets` | Exa Websets |
| `parallel_findall` | Parallel FindAll, `generator: core` |

**Rules:**
- One attempt per task and system. A run that fails or times out keeps what it returned (usually nothing) and is
  scored on it.
- No human input during runs.
- Every system runs in the same session, within the same hours.

## Scoring each row (`judge.py`)

1. **Fetch the cited page.** A plain fetch first; then NewsCatcher's by-link lookup, ScrapingBee and Jina Reader;
   Exa's contents API last. The first that returns text wins. If that text is thin (under 2,000 characters) or never
   names the row's entity, the row is re-read through the other fetchers, and a copy that names the entity replaces
   it. The same chain runs for every system; a fetcher without a key is skipped.
2. **Judge the row against the page.** The judge (Gemini 3.8 Flash, temperature 0, through OpenRouter) sees the task,
   the key fields, the row, and up to 7,000 characters of the page: the start, or for long pages the stretch around
   the first mention of the row's key values. It answers:
   - **qualifies:** the right kind of event, meeting the thresholds and place, inside the window (2 days of
     reporting lag allowed at the edges);
   - **supported:** `yes`, `partial` (the page reports the event but some fields differ or are missing), `no`, or
     `unverifiable` (no readable text, which also means it does not qualify).
   It also names any field the page contradicts and writes a canonical value for each key field.
3. **A row is valid** when it qualifies and is supported (`yes` or `partial`).

The judge prompt is in `judge.py`. The judge does not see which system returned the row.

## Counting distinct events

- **Within a task** (`judge.py`): valid rows with the same canonical key fields (lower case, accents and legal
  suffixes removed) form one event. For tasks keyed by date, dates more than 3 days apart split it.
- **Merging** (`merge.py`): free-text keys split one event ("parliamentary" vs "parliamentary election", "Honor X9e
  Pro" vs "X9e Pro"). Every pair of events whose key fields share at least half their words, and whose dates are
  within 3 days for date-keyed tasks, goes to the judge one pair per call: same real-world event, or not? Confirmed
  pairs merge, most similar first. A merge that would join two events the judge called different is skipped.
  Up to 8,000 pairs per task are checked, most similar first.
- **The pool** of a task is every distinct valid event any system found.
- **A repeat** is a valid row whose event the same system already listed in that task.

## Metrics (`metrics.py`, `score.py`)

| Metric | Definition |
|---|---|
| **Precision (headline)** | distinct valid events ÷ rows returned |
| **Pooled recall** | distinct valid events found ÷ events in the task's pool |
| **F1 (headline)** | harmonic mean of precision and pooled recall |
| Precision, repeats as correct | valid rows ÷ rows returned |
| F1, repeats as correct | harmonic mean of that precision and pooled recall |
| Macro | per task, then averaged over tasks: every task counts the same. The headline. |
| Micro | totals over tasks first: large tasks weigh more |
| Cost per distinct valid event | spend ÷ distinct valid events, at list price |

A task a system did not run is left out of that system's averages; `score.py` says so when it happens.

## Statistics

- **Paired bootstrap over tasks:** for two systems, resample the tasks with replacement 10,000 times and take the
  2.5th and 97.5th percentiles of the mean F1 difference. An interval that excludes zero is a difference at 95%; one
  that crosses zero is a tie.
- **Wins and losses:** tasks where F1 differs by more than 0.02.

## Two phases

A 50-row cap can be what limits a system on a large task. A run may add a second phase at 100 rows (`run.py --rows
100`, its own run id) on the tasks whose pool held more than 50 events in the first phase. It is scored as a
separate run with its own pool.

## Checking the judge (`audit.py`)

A second model (default Claude Opus 5.5) re-judges a seeded random 10% of each system's rows, blind to the first
verdict, with exactly the page text the first judge saw. The report gives agreement, Cohen's kappa, the rows each
judge accepts that the other rejects, and each system's precision as the second judge would score it. If every
system moves by about the same amount, the choice of judge does not change the ranking. Event merges can be audited
the same way: `merge.py --judge <model> --out merged-<name>`.

## Known weaknesses

- **NewsCatcher wrote the tasks** and used them to tune its own agent's settings before this suite. The window is
  new, so the events are new, but the kinds of task are not new to NewsCatcher's agent.
- **NewsCatcher's by-link lookup is one of the page fetchers.** It serves every system's rows the same way, but pages
  in NewsCatcher's own index are the ones it can read, so it may rescue NewsCatcher's rows more often. Run without
  `NC_KEY` to leave it out.
- **The fields reach each API differently:** as a schema for Exa and Parallel; as text in the query for NewsCatcher,
  whose Agent API takes no schema. A column the agent named differently is copied onto the task field when the names
  clearly match (`map_columns` in `run.py`); the judge sees every column either way.
- **One LLM judge** decides validity and merges.
- **Pooled recall is relative** to what the tested systems found.
- **Costs:** Websets' API did not report enrichment cost at the first run, so its figure is a floor. FindAll's cost is
  computed from its price list.
- **Run time** excludes time queued for a slot, which plans that cap concurrent runs add.
