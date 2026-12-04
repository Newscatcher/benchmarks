# Disclosure

- **Conflict of interest.** NewsCatcher builds and sells the News API and the Agent API, systems tested here (the
  `nc_*` configurations), and designed, ran and published these benchmarks.
- **Providers tested.** Listed per suite in `SYSTEMS.md` with endpoint, parameters and the documentation that
  justifies each setting. The rule is the same for every system: the best setting its own documentation recommends
  for the task, with no query hand-tuned per vendor. Variants of NewsCatcher's own configuration are disclosed as
  such.
- **Judge.** One LLM judge at temperature 0 through OpenRouter, blind to which system returned a result: Claude Opus
  5.5 in S1 and S2; Gemini 3.8 Flash in A1, where `audit.py` re-judges a sample with Claude Opus 5.5. Judge prompts
  are in the pipeline code. Re-judging can differ slightly.
- **Pooled recall is relative.** S1 and A1 count the events any tested system found, so they overstate absolute
  recall.
- **A1's tasks were written by NewsCatcher** for an internal benchmark of its own agent, and used to compare that
  agent's settings before the suite existed. Their window was moved, so the events are new. See A1's `METHOD.md`.
- **Data we do not publish.** Exa's results (its terms restrict redistribution) and article snippets. Exa appears
  only in aggregate tables.
- **Reporting.** Each run's README states what changed since the previous run, deviations and failures, and known
  weaknesses. Published runs are never deleted or edited; corrections are added as errata.
- **Contact.** Open an issue in this repository.
