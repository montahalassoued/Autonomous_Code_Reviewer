# Observability

Langfuse traces capture each review, including its agents, LLM calls and tool calls. Tracing is enabled when the Langfuse project keys are set; trace content is secret-masked before export.

## Trace the golden review evaluation

Set the Langfuse project keys and `LANGFUSE_BASE_URL` in `.env`, then run:

```bash
venv/Scripts/python.exe -m eval.review_eval --only sec_sql_injection_search --langfuse
```

The evaluator creates one trace per case and run, with the three agent spans, model generations and tool calls nested under it. It attaches case-level quality, precision, recall and clean-pass scores for the posted review and each agent. These are per-case scores; the local JSON and Markdown reports remain authoritative for the evaluation's micro-averaged totals. The flag is opt-in and does not affect normal evaluation runs.
