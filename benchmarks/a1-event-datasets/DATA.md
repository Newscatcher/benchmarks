# A1 data

`python3 export.py --run <run>` writes your run to `data/<run>/` as flat CSV files, so any aggregation can start
from the rows. The numbers are the same as `score.py`'s: both use `metrics.py`.

**What `--public` leaves out,** for a cut you can share:
- **Exa's rows, Exa's per-task metrics and runs,** and events that only Exa found: Exa's terms restrict
  redistributing its output. Exa appears only in `a1_summary_by_system.csv` and `systems.csv`.
- **Page text:** no table holds it, public or not.

| File | One row per |
|---|---|
| `a1_queries.csv` | task: group, sentence, key fields, typed fields, window |
| `a1_rows.csv` | row a system returned, with every judge label |
| `a1_events.csv` | distinct real-world event in a task's pool |
| `a1_metrics_per_query_window.csv` | system × task: every metric. Each task has one window, so a task is a query-window; the name follows the repository's convention. |
| `a1_calls.csv` | system × task run: rows returned, cost, run time, time queued, error |
| `a1_summary_by_system.csv` | system: macro and micro scores, totals, spend (all systems, Exa included) |
| `systems.csv` | system: vendor, product, settings, how the fields were passed, list price |

**Keys:**
- **`task_id`** is the task's id in `queries.json`.
- **`event_id`** is `<task_id>:<n>`: one real-world event after merging. Event numbers are only meaningful within a
  run.

## `a1_rows.csv`

| Column | Meaning |
|---|---|
| `system`, `row_index` | who returned it, and its position in that system's list (0 = first) |
| `source_url`, `fields_json` | what the system returned: the cited URL, and every other column as JSON |
| `page_fetched_by` | which fetcher supplied the page the judge read: `direct`, `newscatcher`, `scrapingbee`, `jina`, `exa`, or `none` |
| `judge_qualifies` | 1 = the right kind of event, inside the window |
| `judge_supported` | `yes`, `partial`, `no` or `unverifiable` |
| `valid` | 1 = qualifies and supported (`yes` or `partial`) |
| `judge_wrong_fields` | fields the page contradicts, `;`-separated |
| `judge_canonical_json`, `judge_reason` | the judge's canonical key values and its one-line reason |
| `event_id` | the event, on valid rows only |
| `first_of_event` | 1 = the first valid row about this event in this system's list: what distinct precision counts |
| `repeat_of_event` | 1 = a valid row about an event this system already listed: a miss |

## `a1_metrics_per_query_window.csv`

| Column | Formula |
|---|---|
| `rows`, `valid_rows`, `distinct_events`, `repeat_rows` | counts for this system and task |
| `pool_events` | distinct valid events any system found in this task |
| `precision` | `distinct_events ÷ rows` (the headline precision) |
| `recall` | `distinct_events ÷ pool_events` |
| `f1` | harmonic mean of `precision` and `recall` |
| `precision_repeats_as_correct`, `f1_repeats_as_correct` | the same with `valid_rows ÷ rows` |
| `hit_cap` | 1 = the system returned as many rows as the cap allowed |

## `a1_events.csv`

| Column | Meaning |
|---|---|
| `label` | the event's canonical key values, from one of its rows |
| `first_date` | the earliest event date among its valid rows |
| `found_by` | systems that listed it, `;`-separated |
| `valid_rows` | valid rows about it, across those systems |

## Example: macro F1 per system, from the per-task table

```python
import collections, csv, statistics
rows = list(csv.DictReader(open("data/2026-11-24/a1_metrics_per_query_window.csv")))
f1 = collections.defaultdict(list)
for r in rows:
    f1[r["system"]].append(float(r["f1"]))
for system, v in sorted(f1.items(), key=lambda x: -statistics.mean(x[1])):
    print(system, round(statistics.mean(v), 2), len(v), "tasks")
```
