# A1 system configurations (2026-11-24)

**Rule:** every system runs through its public API with its documented defaults, or the setting its own
documentation recommends for this job: one request for a dataset of distinct events, with typed fields and a source
per row. No task is hand-tuned per vendor. Every system receives the same task sentence and, except FindAll, the same instruction line
(`queries.json`); FindAll's ingest step takes the task sentence alone, and its cap is `match_limit`. Only the way the
fields are passed differs otherwise, because the APIs differ. The code is in `run.py`.

| System | Endpoint and parameters | How the fields are passed | Cap | Why |
|---|---|---|---|---|
| `nc_fast`, `nc_standard`, `nc_max` | NewsCatcher Agent API, `POST /agent/runs` · `query` = task sentence + instruction line + "Capture these columns: …" · `mode` = `fast` / `standard` / `max` · `max_rows` = cap | in the query: the API takes no schema, and its documentation says to name the columns in the request | `max_rows` | the API's three modes, all tested |
| `exa_agent` | Exa, `POST /agent/runs` · `query` = task sentence + instruction line · `effort: auto` · `outputSchema` | `outputSchema`: a JSON Schema with one row object per event and `maxItems` = cap | `maxItems` | `auto` is the default effort |
| `exa_websets` | Exa Websets, `POST /websets/v0/websets` · `search.query` = task sentence + instruction line · `search.count` = cap | one enrichment per field (`url` for source_url, `date` for event_date, `number` or `text` otherwise) | `count` | entity and criteria are left for Websets to derive from the query |
| `parallel_findall` | Parallel FindAll, `POST /v1beta/findall/ingest` (`objective` = task sentence) → `POST /runs` (`generator: core`, `match_limit` = cap, the ingested entity type and match conditions) → `POST /runs/{id}/enrich` (`processor: base`) | the enrichment's output schema, every field a string | `match_limit` | `core` is Parallel's recommended generator for 20 to 50 matches (`pro` costs several times more); `base` extracts the fields |

**How rows are read back:**
- **NewsCatcher:** the run's `rows`. A column the agent named differently is copied onto the task field when the
  names clearly match (`map_columns`); the original columns stay in the row.
- **Exa agent:** `output.structured.rows`. A row without a source URL takes the first citation the API grounds it on.
- **Websets:** one row per item, from its enrichments. When the item is itself an article, its URL is the source.
- **FindAll:** one row per matched candidate, from its enrichment output. A row without a source URL takes the first
  citation in the candidate's basis.

**Polling:** every 10 to 20 seconds. Time limits: 120 minutes per run (Exa agent: 60). NewsCatcher's plans cap
concurrent runs, so `run.py` waits up to 3 hours for a free slot; that wait is recorded as `queueMs` and is not
counted as run time.

## Cost

| System | How the cost is computed | First run, 35 tasks at 50 rows |
|---|---|---|
| NewsCatcher | list price: 1,000 / 3,000 / 6,000 NCC per run of up to 50 rows for Fast / Standard / Max, +50% for rows 51 to 100; 1 NCC = $0.001 | $35 / $105 / $210 |
| Exa agent | the cost its API reports (`costDollars.total`) | about $31 |
| Exa Websets | the costs its API reports for searches and enrichments; at the first run it reported none for enrichments, so this is a floor | about $36 + enrichment |
| Parallel FindAll | price list: $2 per run + $0.15 per match + $0.01 per enriched match | about $226 |
| Judge | OpenRouter's reported cost, Gemini 3.8 Flash: rows and merges | about $67 for the first run's two phases (about 14,000 rows, 22,000 merge checks) |
