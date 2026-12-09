# Code index and retrieval

**File purpose:** how the reviewer finds the code around a change (`code_index/`), and why it is not classic RAG.
**Target design:** [ARCHITECTURE.md](ARCHITECTURE.md) (code index, context assembly, context subagent).

## Why not classic RAG

Classic RAG embeds documents, stores them in a vector database and pastes the top-k most *similar* chunks into the prompt. A review asks about *relationships* instead: who calls this function, which test imports it, which guard protects this endpoint. Those answers are exact, and they are rarely similar text. So retrieval here is structural: `code_index/` parses the default branch with tree-sitter into symbols and resolved call edges (no LLM, no embedding), and the agents query it through read-only tools (`find_callers`, `find_tests`, `read_file`, ...), which makes it agentic retrieval. The folder was called `rag/` while it held the removed semantic pipeline.

## New role of retrieval

Context for a review is **structural**: the changed code plus its callers, callees, tests and module-level code, read from the Postgres code index of `main` and filled into a token budget by a deterministic builder. Nothing is "searched for" by similarity in the core path.

Semantic retrieval is reduced to one optional job: **similar code** (duplicate detection, project conventions), via pgvector embeddings in `symbol_embeddings`, used only when enabled and when the context budget still has room (priority 7 in the context builder).

| Need | Target mechanism |
| --- | --- |
| What the change touches | Symbol diff (`content_hash` / `norm_hash`, matched by `qualified_name`) |
| Who is affected | `edges` (`calls`, `imports`, `inherits`) |
| What tests cover it | `edges` (`tested_by`) |
| Config and non-Python references | grep over `files.content` |
| Gaps the rules can't fill | Bounded context subagent returning symbol ids |
| Similar code (optional) | pgvector over `symbol_embeddings` |

## What runs today

The semantic pipeline (Gemini context sentences, Voyage embeddings in ChromaDB, LLM query decomposition, hybrid BM25 + dense search with RRF, 1-hop graph expansion, a local cross-encoder reranker and an LLM judge loop) was **removed** before the structural-vs-legacy eval; the reasons are in [DECISIONS.md](DECISIONS.md) ("Why drop the legacy semantic retrieval before the structural-vs-legacy eval").

The code index and context builder now use PostgreSQL end to end:

1. Before each review, `code_index.repository_sync` reads the default branch SHA from GitHub and checks `repos.indexed_sha` and `schema_version` under a per-repository PostgreSQL advisory lock. A stale index uses `git diff` to identify changed paths, reparses only those files, and re-resolves repository relationships from cached parsed-module metadata. Changed file rows, edges, unresolved calls and the indexed SHA are written in one transaction. A first index, schema-version mismatch, missing parser metadata or unavailable base commit falls back to a full rebuild; synchronization errors fail the job instead of silently reviewing without repository context. A current main-branch push syncs to its `before` SHA so the review sees the pre-push index.
2. The worker checks out the event's repository at the reviewed commit (`app/repo_checkouts.py`) and creates a `PostgresCodeIndex` scoped to that repository. Its bounded read-only tools query PostgreSQL; the deterministic builder selects changed symbols and one-hop callers/callees for `review_context`.
3. `eval.context_quality` and `eval.review_eval` write their fixture checkout to a uniquely named temporary PostgreSQL repo, use the same reader, and remove that row afterward. Unit tests mock individual query results and do not require a database.

There is no NetworkX runtime graph or in-memory index adapter. PostgreSQL is the single structural query implementation used by tools, context selection, and evaluations.

## Comparing PostgreSQL and Neo4j query latency

`eval.context_query_benchmark` compares the current PostgreSQL reader with equivalent Neo4j queries for callers, callees, tests, and two-hop callers/callees. It verifies result parity before reporting warm-cache p50/p95 latency. This is a local, serial query benchmark, not a full review-pipeline or production-load comparison.

The Neo4j driver is optional and is installed separately:

```powershell
venv\Scripts\python.exe -m pip install -r eval\requirements_graph_benchmark.txt
venv\Scripts\python.exe -m eval.context_query_benchmark --repo-path . --samples 30 --warmups 2 --iterations 10
```

Set `DATABASE_URL` and `NEO4J_PASSWORD`; `NEO4J_URI`, `NEO4J_USERNAME`, and `NEO4J_DATABASE` are optional. The benchmark applies pending PostgreSQL migrations, creates a uniquely named temporary PostgreSQL repo, and removes that repo afterward. It also removes its Neo4j nodes, but the Neo4j uniqueness constraint and indexes remain. Use a dedicated disposable Neo4j instance, not a shared or production database; a disposable local container avoids retaining its data and schema.

Do not treat one local run as a database decision. Compare multiple representative repository sizes and repeat runs; result parity must pass before interpreting the latency table.

**What comes next** (see [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md), Phase 6): avoid recomputing every relationship and advance the index to a reviewed main-branch push after posting.
