# CI/CD pipeline

The pipeline is defined in [`.github/workflows/ci-cd.yml`](../.github/workflows/ci-cd.yml). It runs on GitHub Actions.

## When it runs

| You do | Pipeline | Jobs |
| --- | --- | --- |
| Push to a feature branch (no PR) | Doesn't run | none |
| Open a PR into `main`, or push to that PR | Runs | **Offline tests**, **Review eval gate**, **Postgres tests**, then **Docker build** |
| Push or merge into `main` | Runs | **Offline tests**, **Review eval gate**, **Postgres tests**, then **Docker build** and **Deploy** (once Azure is configured, and only if checks passed) |
| "Run workflow" in the Actions tab | Runs | Same as a push to `main` |

If a job fails, the jobs after it don't run, so code that fails its tests never gets built or deployed.

## Job 1: Offline tests

This job installs Python 3.11 (the same version as the Docker image) and `requirements.txt`. Then it runs only the tests that make **no network calls and need no API keys**: every LLM and GitHub call is replaced with a fake. So it's fast, free and deterministic.

| Test file | What it checks |
| --- | --- |
| `test_pipeline_offline.py` | Runs the real LangGraph pipeline with fake LLMs and small PostgreSQL-reader result stubs. It checks routing, finding aggregation, structural context delivery and tool availability. |
| `test_symbol_extractor.py` | Extracts functions, methods, classes and module symbols from source files. |
| `test_call_resolver.py` | Resolves only provable call and test edges, including imports and class methods. |
| `test_code_indexer.py` | Builds the pure code-index data model and verifies index-writer behavior without a database. |
| `test_postgres_context.py` | Mocks specific query rows and checks SQL scoping, typed results and module-symbol filtering. |
| `test_state.py` | The shared review state: the shape of a `Finding`, and that parallel agent results are merged instead of overwritten |
| `test_synthesizer.py` | The final Markdown review: sorted by severity, the summary counts, and the "no issues found" case |
| `test_webhook.py` | The GitHub webhook endpoint:<ul><li>rejects a missing or invalid HMAC signature (401)</li><li>ignores non-PR events and actions</li><li>schedules a review for `opened` and `synchronize`</li><li>returns 400 for a malformed payload</li></ul> |
| `test_main.py` | App startup and `GET /health`, with indexing mocked |

The other integration tests call real APIs (Groq, GitHub) and use quota; the Postgres-only tests run in the CI service job above. API tests run on demand through the separate **integration-tests** workflow (Actions tab, then "Run workflow").

## Job 1a: Review eval gate

Replays the recorded model answers of the review eval (`eval/recordings/review_eval_calls.jsonl`) through the current code, with `python -m eval.review_eval --offline --baseline eval/baselines/review_eval_baseline.json`, and fails if any golden PR now gets a worse review than the baseline: a lower score, fewer bugs found, more noise, duplicates or forbidden findings, or a new error. The job starts the same disposable Postgres service as the integration job because the evaluator reads the real structural index. It applies migrations and deletes its uniquely named fixture index at the end. A replay is deterministic, so every change it reports comes from the code (post-processing, merger, locator, synthesizer, scoring), not from the model. No API key, no quota; the report is added to the run's summary page. A case whose requests changed (a prompt, a tool or the client) is listed as stale instead of failing, and a gate that could replay no case fails. The deploy waits for it.

## Job 1b: Postgres tests

Runs next to the offline tests, against a throwaway `pgvector/pgvector:pg16` service container (the image docker compose uses) with `DATABASE_URL` set. It applies the migrations and runs `tests/integration/test_postgres_dedupe.py` (dedupe claim and release, the review lifecycle, the stored LLM cost) and `tests/integration/test_index_writer.py` (the index writer and Postgres context reader). No API key, no quota. The deploy waits for it, so a migration that fails on Postgres is never deployed.

The context-quality evaluator is a separate manual command, `python -m eval.context_quality`. It uses the same temporary-index lifecycle and measures context precision/recall against Postgres without calling an LLM.

The whole-review harness also reports context precision and recall for golden PRs that have `context_expected_symbols` labels. The current review dataset has four such labelled cases; unlabeled cases do not contribute to these metrics. Each review's tools read the edited PR checkout while structural selection uses the indexed fixture, matching the worker's PR checkout plus default-branch index. Run the harness in `structural` mode (the default) to evaluate the production context path, or in `tools` mode to omit prepared context while retaining agent tools:

```bash
venv/Scripts/python.exe -m eval.review_eval --mode structural --runs 1
venv/Scripts/python.exe -m eval.review_eval --mode tools --runs 1
```

For Langfuse experiments, use `--langfuse`; the evaluator creates `review-eval-golden-prs` in the configured project when it does not exist, then adds missing golden cases. Each review runs as a dataset-linked experiment item and receives deterministic review and context scores. Tasks are sequential to respect configured Groq request pacing. Local JSON/Markdown results remain authoritative.

```bash
venv/Scripts/python.exe -m eval.review_eval --mode structural --runs 1 --langfuse
```

Live runs call Groq. The 20-case dataset may exceed the shared model's daily token quota; recorded calls let a rerun resume without paying again for completed answers. Use `--offline` after calls are recorded to replay and compare without API usage.

## Job 2: Docker build

This job builds the production image from the [`Dockerfile`](../Dockerfile) to prove it still builds. On PRs it **doesn't push** the image anywhere. Docker layers are cached between runs, which keeps later builds fast.

## Job 3: Deploy

This job runs only on `main`, and only once the Azure variables exist in GitHub. Until then it shows as **skipped**, not failed. Two Container Apps run the same image: the **API** (`CONTAINER_APP_NAME`) verifies webhooks and enqueues reviews, and the **worker** (`WORKER_APP_NAME`) runs the reviews from the queue, checking out each job's commit. When it does run:

1. Log in to Azure with OIDC, so no password is stored in GitHub.
2. Push the image to Azure Container Registry, tagged with the commit SHA.
3. Update the **worker** to that image and wait until its new revision is running (up to 5 minutes). It has no public URL, so there is no HTTP check.
4. Update the **API** to that image and wait up to 3 minutes until the **new** revision's `/health` returns `ok`.

The worker goes first, so a consumer exists before the API starts enqueueing. The worker's "running" check only proves its container started. Reviews queued before it reads the queue wait there; none are lost.

The setup is in [`infra/README.md`](../infra/README.md).

## End-to-end workflows

[`e2e-tests.yml`](../.github/workflows/e2e-tests.yml) runs on pull requests and pushes. It starts the real Compose gateway, API, Azurite queue, and PostgreSQL, sends a signed push webhook, and exercises the worker queue lifecycle with a fake review boundary. It uses no Groq or GitHub credentials.

[`e2e-real-services.yml`](../.github/workflows/e2e-real-services.yml) is manual because it consumes Groq quota and uses a real GitHub commit range. Provide `GROQ_API_KEY`, `E2E_GITHUB_TOKEN` with permission to read and comment on the target repository, and `E2E_WEBHOOK_SECRET`, then enter an existing `before_sha`/`after_sha` range containing code changes.
