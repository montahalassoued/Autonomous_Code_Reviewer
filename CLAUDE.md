# CLAUDE.md

Autonomous multi-agent GitHub PR reviewer. A GitHub webhook hits FastAPI and enqueues a job, a worker runs a LangGraph pipeline that gathers repo context, the domain agents analyze the diff in parallel, and a synthesizer posts the review back to GitHub.

**Current design:** context is **structural**, not semantic. The worker tools and deterministic context builder read symbols and edges from PostgreSQL; the indexer CLI exists, but automatic worker synchronization is not built yet. Three agents (Security, Logic, Quality) review the diff; a bounded context subagent is planned. See `docs/ARCHITECTURE.md`. The legacy semantic retrieval (Gemini chunks, Voyage, Chroma, BM25, reranker, judge loop) and NetworkX graph were removed.

## Working with me (these rules come first)

These rules override any skill or subagent instruction that says otherwise.

1. **Terminal commands: there are two kinds.**
   - **Run these yourself, without asking me:** local git work (`git status`, `diff`, `log`, `show`, create/switch a local feature branch, `add`, `rm`, `restore` on files you changed, and `commit` on that branch following the `commit-message` skill), the offline unit tests (`pytest tests/unit`), and read-only checks. After each commit, tell me the commit title and which files went into it.
   - **Give these to me to run, because I want to learn them:** Docker (`docker build/run/compose`), Azure (`az ...`), `git push` and any other command that touches GitHub or the cloud, `pip install`, starting servers (`uvicorn`), tests that make real API calls (they use quota), and anything destructive (`git reset --hard`, force-push, deleting branches). For each one:
     - Give the exact command in a code block, ready to copy.
     - Explain what it does, what each important flag means, and what output to expect.
     - Wait for me to run it and paste the result before continuing.
2. **Show me every file change.**
   - Before editing, say which files you're going to change and why.
   - After editing, list every changed file as a clickable link, with a short summary of what changed in each one.
   - Never change files I didn't expect without telling me.
3. **Explain before asking.** Before asking me any question, first explain the context: what you found, what the options are, and what each option means for the project. Then ask the question, so I can read the explanation before I answer.
4. **Use a feature branch and PR for every change.** Start from an up-to-date `main` (ask me to run `git pull` if it may be behind), create a descriptive feature branch, and commit each logical step there with unit tests green before code commits. Give me the exact `git push -u origin <branch>` command and wait for me to run it; I will open a PR targeting `main`. Review the PR checks before merge. Never merge unless I ask, and do not commit directly to `main`. Follow the `git-workflow` skill.
5. **Senior-level structure.** Every new file and folder goes in the folder for its role, with a name that says that role (never `utils.py`, `helpers.py`, `new.py`). Follow the `project-structure` skill.

## Project layout

```text
app/        api/ (HTTP routers) · jobs/ (queue, dedupe, trigger policy) · main.py (API) · worker.py · bootstrap.py · repo_checkouts.py (the job's repo at its commit)
review/     context/ (context_builder.py and future context selection/measurement) · diff/ (diff_budget.py, diff_line_map.py) · findings/ (finding_locator.py, finding_merger.py) · safety/ (injection_detector.py, output_sanitizer.py, secret_redactor.py, untrusted_input.py) · observability/ (review_metrics.py, review_tracing.py) · pipeline/ (graph.py, state.py, synthesizer.py) · llm/ (llm_client.py) · agents/ (agent_runner.py, prompt_assembler.py, prompts/ shared, tools/ shared, one folder per agent: security/ logic/ quality/ with agent.py, prompts/*.md, rules.py, examples.json, tools/ (toolset.py + one file per own tool))
code_index/        PostgreSQL indexer and reader: file_classifier · symbol_extractor · call_resolver · code_indexer (CLI) · index_writer · postgres_context
tools/      external service clients (GitHub: github_tools.py, github_auth.py for App or token credentials)       db/      postgres.py · migration_runner.py · migrations/*.sql
eval/       llm_benchmark.py (CLI) · benchmark/ (dataset schema, scoring, metrics, report, call cache) · review_eval.py (CLI) · context_quality.py (Postgres-backed context precision/recall) · context_query_benchmark.py (Postgres vs. Neo4j query latency) · review_harness/ (case builder, temporary Postgres index, recorded client, review scoring and report) · fixtures/review_repo/ · dataset/ · results/   infra/   Azure setup · gateway/ (Nginx reverse proxy in front of the API in compose)
tests/      unit/ (offline, CI) · integration/ (real APIs, manual) · conftest.py
docs/       IMPLEMENTATION_PLAN, CI, SETUP, DECISIONS, ...
```

## Pipeline (current code)

```text
GitHub App webhook (push, pull_request) → app/api/webhook.py (verify, trigger policy, dedupe, enqueue) → Azure Storage Queue → app/worker.py → review/pipeline/graph.py (LangGraph)
  START → security | logic | quality  (parallel, one shared runner: review/agents/agent_runner.py, bounded read-only tools)
        → join_agents (barrier) → synthesizer → END   (forward-only: always terminates)
  then app/worker.py re-checks a PR's head and upserts its summary comment, or comments on the pushed commit (tools/github_tools.py)
```

- **Shared state:** `review/pipeline/state.py` holds `ReviewState`. `findings` and `failed_agents` use an `operator.add` reducer so parallel agents don't overwrite each other. An agent that raises is caught in `review/pipeline/graph.py` (partial review naming its category); if all three fail, `join_agents` raises so the job is retried. The context builder creates `review_context` from Postgres symbols and call edges before agents run; their tools query the same index.
- **Startup:** the API (`app/main.py`) creates the job queue (`JOBS_BACKEND=memory|azure`) and the dedupe store (`DEDUPE_BACKEND=memory|postgres`; postgres applies the SQL migrations in `db/migrations/` first and dedupes on the `reviews` table). The worker (`python -m app.worker`) compiles the graph once (`app/bootstrap.py`); per job, `app/repo_checkouts.py` checks out the event's repo at the reviewed commit and scopes a Postgres reader to that repository. The index must already exist; the worker does not yet synchronize it. Pull requests are reviewed on open/synchronize; pushes of code to a branch too, posted as a commit comment. Per job it records the `reviews` lifecycle (`running` → `posted` | `skipped` | `failed`, `app/jobs/review_status.py`, same backend as the dedupe) and checks a PR's head before reviewing and before posting, so a closed PR or an older commit is `skipped`, never posted.
- **No web UI:** reviews are triggered only by the GitHub webhook. The Streamlit dashboard was removed.

## Commands

```bash
venv/Scripts/python.exe -m pytest tests/unit   # fast, no API calls
venv/Scripts/python.exe -m pytest tests/integration    # REAL Groq/GitHub calls - uses quota, user runs it
venv/Scripts/python.exe -m eval.context_quality       # PostgreSQL required; deterministic, no LLM calls
uvicorn app.main:app --host 0.0.0.0 --port 8000         # API
docker-compose up --build                               # full stack (azurite + postgres + api + worker)
venv/Scripts/python.exe -m db.migration_runner           # apply SQL migrations to DATABASE_URL
```

## Environment

Copy `.env.example` to `.env`. You need `GROQ_API_KEY`, `GITHUB_WEBHOOK_SECRET`, `ALLOWED_OWNERS` (owners whose every repo is reviewed), and either a GitHub App (`GITHUB_APP_ID` + `GITHUB_APP_PRIVATE_KEY`, see `docs/GITHUB_APP.md`) or `GITHUB_TOKEN` for local tests. `GOOGLE_API_KEY` is optional (only the benchmark's Gemini models). `DATABASE_URL` is set by docker compose; set it yourself only to reach Postgres from your machine. Never commit `.env`.

## Conventions

- **Comments are one short `#` line.** No `"""` header at the top of files (the file and folder names say the role), no multi-line docstrings, no Args/Returns blocks. The longer *why* goes in `docs/DECISIONS.md`. See the `clean-code` skill.
- **API clients:** each module has a `_build_*_client()` that reads its key from the environment and raises a clear `RuntimeError` if it's missing.
- **LLM output parsing never crashes the pipeline.** A malformed response degrades to zero findings, and invalid findings are dropped and logged (see `parse_findings` / `to_finding` in `review/agents/agent_runner.py`).
- **Review agents** (security, logic, quality) are each a folder (`agent.py`, `prompts/NN_*.md`, `rules.py`, `examples.json`); the Groq call, parsing and validation are in `review/agents/agent_runner.py`. Each agent's model is `SECURITY_AGENT_MODEL` / `LOGIC_AGENT_MODEL` / `QUALITY_AGENT_MODEL`, else `REVIEW_AGENT_MODEL` (default `openai/gpt-oss-120b`, chosen for all three on 2026-10-22); `FALLBACK_AGENT_MODEL` takes over an agent whose model returns a 429, and is unset because no free model fits (see `docs/DECISIONS.md`). Pick models from the "Best model per agent" section of the `eval/llm_benchmark.py` report. An answer that is cut off, empty or not a JSON array fails its agent (partial review), never "no issues". Use the `add-review-agent` skill to add or change a reviewer.
- **Tests:** `tests/unit/` (offline, mocked, run in CI) and `tests/integration/` (real APIs, auto-marked `integration`). Use the `write-tests` skill.
- **Architecture decisions** go in `docs/DECISIONS.md`. Use the `log-decision` skill.
- **Commits** are a single title line `type(scope): summary` with no Co-Authored-By or Claude attribution. Use the `commit-message` skill. A hook enforces this.
- Build order and status: `docs/PROGRESS.md`. Deeper docs: `docs/ARCHITECTURE.md`, `docs/CODE_INDEX.md`, `docs/AGENTS.md`.

## Gotchas

- The routing functions in `review/pipeline/graph.py` return real node names. `add_conditional_edges` must **not** get a mapping dict when fanning out to a list.
- The graph is forward-only. Domain agents point to `join_agents`, which goes straight to `synthesizer`. Never add an edge back to the agents after `join_agents`, because the old supervisor loop never terminated on clean PRs.
- Context block ids are `file::qualified_name`, built from the indexed symbol's file and qualified name. Never build ids by hand.
- Implementation roadmap: `docs/IMPLEMENTATION_PLAN.md` (Phase 0 is done). What is built today: `docs/PROGRESS.md`.
- Langfuse tracing is forced off in `tests/conftest.py` (`LANGFUSE_TRACING_ENABLED=false`), because the real `.env` may hold keys; tracing tests swap in a fake client.
- Tests that set env vars must **force** them (`os.environ[...] = ...`), not use `setdefault`, because other tests `load_dotenv()` the real `.env`.
- Evaluation: `eval/llm_benchmark.py` compares models and prompts on the real agent prompts, scored like production (`eval/benchmark/scoring.py`). Re-score a saved run for free with `--replay <results.json>`; a real run uses quota (the user runs it). Decide only on 3 runs and a gap of at least 2 cases. `eval/review_eval.py` runs whole reviews (the production graph: agents with tools, then the synthesizer) on the golden PRs of `eval/dataset/review_eval_cases.json` against `eval/fixtures/review_repo/`; recorded calls replay for free with `--offline`.
