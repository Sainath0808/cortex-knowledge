# Cortex — Complete Project Deep Dive (Start to End)

This is the "own the whole project" document. Read it top to bottom once, then use the
section headings as a revision checklist. Every number below comes from the code
(file references included) so you can defend it.

Companion: [interview-guide.md](interview-guide.md) (short pitch + demo script).

## Visual overview

![Cortex system architecture](images/cortex-architecture.svg)

The diagrams below show the two main runtime flows in more detail:

![Cortex document ingestion flow](images/cortex-ingestion-flow.svg)

![Cortex question answering flow](images/cortex-chat-flow.svg)

### Application screens

These screenshots are illustrative. Chat and settings show a sample local run (with the
endpoint masked); the older document, knowledge-base, and dashboard images use sample
responses and may not reflect the current UI or live data.

#### Chat and cited answers

![Cortex chat screen showing an answer with a document citation](images/cortex-ui-chat.png)

#### Document management

![Cortex documents screen showing ingestion status and knowledge-base assignment](images/cortex-ui-documents.png)

#### Knowledge bases

![Cortex knowledge-base management screen](images/cortex-ui-knowledge-bases.png)

#### Runtime settings

![Cortex runtime settings screen for model and retrieval configuration](images/cortex-ui-settings.png)

#### Usage and evaluation dashboard

![Cortex admin dashboard with sample usage and evaluation data](images/cortex-ui-dashboard.png)

---

## 1. One-line, 30-second, and 2-minute versions

**One line:** Cortex is a secure, multi-user document Q&A assistant: upload documents,
ask questions, get streamed answers with citations, grounded only in documents you own.

**30 seconds:**
> I built Cortex, an enterprise knowledge assistant. Users upload PDFs/text into knowledge
> bases; a background worker chunks and embeds them into Qdrant while PostgreSQL stays the
> source of truth. When a user asks a question, a LangGraph agent decides whether to search;
> retrieval is hybrid — vector search plus BM25, merged with Reciprocal Rank Fusion and
> reranked by an LLM — and always filtered by the authenticated owner. Answers stream over
> SSE with citations, pass through injection/PII/leak guardrails, and every model call is
> traced with tokens, latency, and cost.

**2 minutes:** add (1) why hybrid search, (2) async ingestion with status tracking,
(3) tenant isolation enforced by the server, not the model, (4) evaluation harness with
retrieval metrics + LLM-judge faithfulness, (5) Docker/Kubernetes/CI deployment.

---

## 2. The problem and why this design

| Problem | Cortex's answer |
|---|---|
| LLMs hallucinate about private data | RAG: retrieve evidence at question time, cite chunk IDs |
| Pure vector search misses exact terms (IDs, error codes) | Hybrid dense + BM25, fused with RRF |
| Users must not see each other's documents | Owner/knowledge-base filters injected server-side into *both* search engines |
| Parsing + embedding is slow | Async ingestion via Redis/arq worker, status `pending→processing→ready/failed` |
| Users wait for long answers | Token streaming over Server-Sent Events |
| Prompt injection / data leakage | Layered guardrails: heuristics, LLM classifier, PII redaction, output leak moderation |
| "Is it getting better or worse?" | Golden-set evals (P@k, R@k, MRR, hit-rate, faithfulness) stored per run |
| LLM cost surprises | Every call records tokens, latency, estimated USD in `llm_usage` |

---

## 3. Tech stack — and *why* each choice

| Area | Choice | Why (be ready to say this) | Alternative you considered |
|---|---|---|---|
| API | FastAPI (async) | Native async I/O for LLM/DB calls, Pydantic validation, OpenAPI docs | Flask (sync), Django (heavier) |
| ORM | SQLAlchemy 2 async + Alembic | Typed models, async sessions, versioned migrations (4 so far) | Raw SQL, Prisma |
| Relational DB | PostgreSQL | Transactions, constraints, source of truth for docs/chunks/chats | — |
| Vector DB | Qdrant | Payload filtering (owner/KB) during ANN search, cosine HNSW, easy Docker | pgvector (simpler, one store), Pinecone (managed) — see [ADR 0001](adr/0001-postgres-plus-qdrant.md) |
| Queue | Redis + arq | Async-native Python job queue, retries (`max_tries=3`), timeouts (`job_timeout=600`) | Celery (sync-first, heavier) — [ADR 0003](adr/0003-arq-async-ingestion.md) |
| Agent | LangGraph | Explicit state graph: guard → agent → tools loop with a hard budget | Plain LangChain AgentExecutor (less control) — [ADR 0002](adr/0002-langgraph-agent.md) |
| LLM | Azure OpenAI or any OpenAI-compatible endpoint | One provider seam (`build_provider_client`); swap to OpenAI/Ollama/LiteLLM via config | — |
| Embeddings | `text-embedding-3-large`, 3072 dims | Strong quality; dims configurable | Smaller model = cheaper/faster |
| Frontend | React + Vite | Fast dev server, simple SPA | Next.js (SSR not needed) |
| Tool protocol | MCP server (FastMCP) | Exposes the same retrieval to external agents (Claude Desktop, VS Code) — [ADR 0004](adr/0004-mcp-server.md) |
| Observability | structlog JSON logs, OpenTelemetry traces, Prometheus `/metrics` | Request IDs correlate logs; spans per LLM/RAG step |
| Deploy | Docker, Kubernetes manifests, GitHub Actions | API HPA 2→10 replicas, worker 2 replicas, images pushed to GHCR |

---

## 4. Repository map

```
backend/app/
  main.py                 app factory, middleware order, error handler, /metrics
  core/                   config (pydantic-settings), security (JWT/bcrypt), logging, telemetry, exceptions
  middleware/             rate_limit.py (Redis sliding window), request_context.py (request IDs)
  api/v1/                 auth, documents, knowledge_bases, chat (+ /stream SSE), search, settings, admin, health
  services/               chat_service, document_service, knowledge_base_service (business logic)
  db/                     models.py, session.py, repositories/ (data access)
  workers/                queue.py (enqueue), worker.py (arq ingest + reindex)
agents/                   graph.py (LangGraph), tools.py, memory.py, state.py
ai/
  llm/                    client.py (single LLM gateway), prompts.py, costs.py
  rag/                    chunking, embeddings, vectorstore (Qdrant), bm25, retriever, reranker, query_rewrite, pipeline
  guardrails/             injection.py, pii.py, moderation.py
  evals/                  retrieval_metrics, llm_judge, run_evals, datasets/golden.jsonl
mcp_server/server.py      MCP tools: knowledge_search, list_documents, resource cortex://stats
database/migrations/      Alembic 0001 → 0004
deployment/               Dockerfiles, nginx, Kubernetes manifests
frontend/src/             Login, Chat, Documents, KnowledgeBases, Settings, Dashboard
```

**Layering rule:** API route → service (business rules, authorization) → repository (SQL).
Only `ai/llm/client.py` talks to the OpenAI SDK, so retries/cost/tracing are uniform.

---

## 5. Data model (PostgreSQL)

| Table | Key fields | Notes |
|---|---|---|
| `users` | email, hashed_password (bcrypt), role (`admin/member/viewer`), is_active | |
| `knowledge_bases` | owner_id, name | Unique `(owner_id, name)` |
| `documents` | owner_id, knowledge_base_id (nullable, `SET NULL`), title, status, content_sha256, chunk_count, error | Unique `(owner, kb, content_sha256)` → duplicate-upload protection |
| `document_chunks` | document_id (`CASCADE`), chunk_index, content, token_count | Canonical chunk text; Qdrant point ID = chunk ID |
| `conversations` | user_id, knowledge_base_id | Scope is persisted with the conversation |
| `messages` | conversation_id, role, content, citations | |
| `llm_usage` | operation, model, tokens, cost_usd, latency_ms, request_id, user_id | Powers the admin dashboard |
| `eval_runs` | kind, metrics (JSON), dataset_size | Trend tracking for evals |

**Qdrant payload per point:** `owner_id`, `knowledge_base_id`, `document_id`,
`document_title`, `content` — with keyword payload indexes for fast filtering.
Distance: **cosine**.

**Why chunk text in both stores?** Postgres is canonical (BM25 reads it, re-index uses it);
Qdrant has a copy in the payload so vector hits can be returned without a DB round-trip.
Qdrant is rebuildable from Postgres (`reindex_document`).

---

## 6. End-to-end flows (explain these on a whiteboard)

### 6.1 Authentication

1. `POST /auth/register` → bcrypt hash → user (duplicate email → **409**).
2. `POST /auth/login` → same error for wrong email or password (no account enumeration on login).
3. Returns **access token (30 min)** + **refresh token (7 days)**, HS256 JWT with `sub`, `role`, `type`, `iat`, `exp`.
4. Every protected route uses `get_current_user`: decode, check `type == access`, load user, check `is_active`.
5. `require_role(UserRole.admin)` guards the admin router.
6. Startup refuses a weak/default `JWT_SECRET_KEY` outside `local/test/ci`.

### 6.2 Upload and ingestion

```mermaid
sequenceDiagram
  participant UI
  participant API
  participant PG as PostgreSQL
  participant R as Redis/arq
  participant W as Worker
  participant Q as Qdrant
  participant LLM as Embedding API
  UI->>API: POST /documents (file, knowledge_base_id)
  API->>API: validate type + size (20 MB), extract text, sha256
  API->>PG: duplicate check (owner, kb, hash); insert document(status=pending)
  API->>R: enqueue ingest_document(document_id, text)
  API-->>UI: 201 {status: pending}
  W->>PG: status=processing
  W->>W: chunk (recursive / fixed / structure_aware / semantic)
  W->>PG: insert document_chunks
  W->>LLM: embed in batches of 64
  W->>Q: upsert points (id=chunk_id, vector, payload with owner/kb)
  W->>PG: status=ready, chunk_count  (or failed + error)
```

Talking points: API never blocks on embedding; worker retries 3× with 600 s timeout;
UI polls status; failures are visible with an error message; re-index re-embeds from
Postgres chunks (useful after changing embedding model).

### 6.3 Chat (the core flow)

```mermaid
flowchart LR
  A[POST /chat/stream] --> B[Auth + load/create conversation, check owner]
  B --> C[Injection check: regex + LLM classifier]
  C --> D[PII redaction]
  D --> E[LangGraph: guard node]
  E --> F[agent node: LLM decides]
  F -->|tool call| G[knowledge_search / calculator / kb_stats]
  G --> F
  F -->|final answer| H[Streaming leak moderator]
  H --> I[SSE tokens to UI]
  I --> J[Persist message + citations, record usage]
```

- **Memory:** last messages trimmed to **3,000 tokens**, newest first; tool transcripts not replayed ([memory.py](../agents/memory.py)).
- **Budget:** `MAX_TOOL_CALLS = 6` stops runaway loops ([graph.py](../agents/graph.py)).
- **Injected state:** `user_id` and `knowledge_base_id` are injected into tools via LangGraph `InjectedState`; the LLM *cannot* set them. This is the key security answer.
- **Citations** are collected in a context-variable scope during tool execution, then saved with the assistant message.

### 6.4 Retrieval pipeline (inside `knowledge_search`)

1. **Query rewriting** (optional, `RAG_QUERY_REWRITING`): "what about the second one?" → standalone query using recent history.
2. **Embed query.**
3. **In parallel** (`asyncio.gather`):
   - Qdrant dense search, filter `owner_id` (+ `knowledge_base_id`, `document_ids`), top-k = **12**.
   - BM25 over the owner's chunks from Postgres (bounded to **10,000** chunks), top-k = 12.
4. **RRF fusion:** `score = Σ 1/(60 + rank)` — rank-based, so different score scales don't matter.
5. **LLM rerank:** each candidate scored 0–10 in parallel (JSON output); keep top **5**. If a scoring call fails, that chunk ranks after successfully scored ones but keeps its fused order.
6. **Context build:** `[chunk_id] (from: title)\ncontent` blocks up to **6,000 tokens**.

### 6.5 Streaming and output moderation

SSE events stream tokens. The `StreamingOutputModerator` holds back a small look-ahead
buffer so that a system-prompt leak pattern split across tokens is still caught *before*
it reaches the user; if flagged, the rest is replaced with a safe message.

### 6.6 Move document between knowledge bases

Only `ready` docs; caller must own both doc and destination KB; hash-uniqueness checked in
destination; Qdrant payload updated, then Postgres committed; if commit fails, Qdrant
payload is restored (compensating action). Crash between the two → needs outbox/reconciler (known gap).

### 6.7 Evaluation

Admins can run the built-in sample from **Dashboard → Evaluation runs** against their
own ready documents, or use `python -m ai.evals.run_evals [--skip-generation]` with
`EVAL_OWNER_ID`. Retrieval reports precision@5, recall@5, MRR, and hit-rate@5; the full
run adds LLM-judge faithfulness. Results are stored in `eval_runs` and shown on the
dashboard.

### 6.8 MCP server

`python -m mcp_server.server` (stdio). Tools: `knowledge_search(query, top_k≤20)`,
`list_documents`; resource `cortex://stats`. Runs as a configured service account
(`MCP_OWNER_ID`) — same retrieval code and owner filter as the app.

---

## 7. Component deep dives (likely "go deeper" questions)

### Chunking ([chunking.py](../ai/rag/chunking.py))
- Default **recursive**: paragraphs → sentences → raw token split; greedy pack to **512 tokens** with **64-token overlap** (tiktoken `cl100k_base`).
- **fixed**: exact token windows, stride = 512 − 64.
- **structure_aware**: splits on Markdown headings, repeats the heading inside each chunk (better context for retrieval).
- **semantic**: embeds sentences, starts a new group when adjacent cosine similarity < **0.72**, then enforces token limit.
- Why overlap? Facts at chunk boundaries remain retrievable. Trade-off: more storage/embedding cost.

### BM25 ([bm25.py](../ai/rag/bm25.py))
Hand-implemented Okapi BM25 (k1, b, IDF with log smoothing) over the authorized chunk set
loaded per query. Honest limit: O(corpus) per query; production fix = Postgres
`tsvector` + GIN index or OpenSearch, keeping the same owner filter in the SQL.

### LLM client ([client.py](../ai/llm/client.py))
- Tenacity retry with exponential backoff (1–20 s) **only** on rate-limit/timeout/connection errors; SDK's own retries disabled to avoid double retry.
- After retries → `UpstreamAIError` → HTTP **502** with a friendly message.
- Each call: OpenTelemetry span with model/tokens/cost, row in `llm_usage`; usage recording never breaks the request.

### Guardrails ([ai/guardrails](../ai/guardrails))
| Layer | Where | Behavior |
|---|---|---|
| Regex heuristics | chat_service + graph guard node | Zero-latency block of "ignore previous instructions", DAN, fake `<system>` tags… |
| LLM classifier | chat_service | JSON verdict; **fails open** (availability) — flip to fail-closed for high-risk |
| PII redaction | before LLM/logging | email, SSN, credit card, phone via regex (names/addresses need NER — limitation) |
| Prompt design | prompts.py | Retrieved text treated as data, answer only from context |
| Output moderation | streaming | Detects system-prompt leakage, replaces output |

### Rate limiting ([rate_limit.py](../backend/app/middleware/rate_limit.py))
Redis sorted-set sliding window, **60 requests / 60 s**. Key = verified JWT `sub`
(`user:<id>`) or client IP (`ip:<addr>`) for anonymous/invalid tokens, so random bearer
strings can't create fresh buckets. **Fails open** if Redis is down. Health, metrics,
docs are exempt.

### Middleware order (Starlette: last added = outermost)
CORS (outermost, so even 429s carry CORS headers) → RequestContext (request ID, timing
logs) → RateLimit → routes.

### Cost tracking ([costs.py](../ai/llm/costs.py))
Per-model price table × tokens = estimate (not an invoice). Dashboard aggregates by
period/operation/model.

---

## 8. Security summary (common interview area)

- Passwords: bcrypt via passlib.
- Tokens: short-lived access (30 min), refresh (7 days), token-type check prevents using a refresh token as access token.
- Authorization: ownership checks in services (`doc.owner_id != user.id`), admin role for admin endpoints and admin-level document actions.
- Read-only role: `viewer` users can browse knowledge bases and documents and use chat, but cannot upload, reindex, delete, move documents, or create/delete knowledge bases. Write access is enforced by a shared API dependency; ownership checks still apply to members.
- Tenant isolation: owner filter in **both** Qdrant and BM25; KB ID never trusted as authorization alone.
- Uploads: content-type allowlist, 20 MB cap (reads `MAX+1` bytes to detect overflow without loading huge files).
- Secrets: env-based config; production refuses weak JWT secrets; K8s secret example uses placeholders.
- CORS: configurable `CORS_ORIGINS`.
- Docs (`/docs`) disabled when `ENVIRONMENT=production`.

---

## 9. Deployment and operations

- **Local:** `docker compose up` for Postgres (host **5433** → container 5432), Redis, Qdrant; run API (uvicorn), worker (arq), frontend (Vite 5173).
- **Kubernetes:** namespace + ConfigMap (`ENVIRONMENT=production`), secrets, API Deployment (2 replicas, HPA 2–10), worker Deployment (2), datastores (Postgres and Qdrant as single-replica StatefulSets with PVCs, Redis as a Deployment), Ingress.
- **CI (GitHub Actions):** Ruff lint, pytest with coverage (SQLite in-memory), frontend build; on `main` build and push API/worker images to GHCR.
- **Observability:** JSON logs with `request_id` & `user_id`; OTLP traces (`OTEL_ENABLED`); Prometheus `/metrics`.

---

## 10. Gap review — what's improved, what's still open

### Fixed during this review
| Gap | Fix |
|---|---|
| Rate limiter keyed on the last 24 chars of the `Authorization` header (spoofable; docstring claimed JWT `sub`) | Keys on verified `sub`, falls back to IP; unique sorted-set members so same-timestamp requests aren't merged |
| Default `dev-only-secret` JWT key would be accepted in production | Settings validator rejects weak/short secrets outside local/test/ci |
| CORS origin hard-coded to `localhost:5173` | `CORS_ORIGINS` setting |
| Duplicate registration returned 403 | Returns 409 Conflict |
| Reranker fallback mixed a tiny RRF score ×10 with 0–10 LLM scores | Failed chunks deterministically rank after scored ones, keeping fused order |
| `viewer` role did not prevent content-management writes | Shared role dependency now blocks viewer document and knowledge-base mutations while retaining read/chat access |

### Still open (say these proactively — it shows maturity)
| # | Gap | Impact | Proposed fix |
|---|---|---|---|
| 1 | Refresh tokens are stateless: no rotation-reuse detection, no logout/revocation | Stolen refresh token valid 7 days | Store `jti` in Redis/DB, rotate and revoke on use/logout |
| 2 | Tokens stored in `localStorage` | XSS could steal them | httpOnly secure SameSite cookie for refresh token, access token in memory |
| 3 | Registration reveals whether an email exists | Account enumeration | Generic response + email verification flow |
| 5 | BM25 loads up to 10k chunks per query | Latency/memory at scale; results silently capped | Postgres full-text (GIN) or OpenSearch |
| 6 | Postgres ↔ Qdrant dual write without a shared transaction | Divergence on crash | Transactional outbox + periodic reconciler |
| 7 | Pointwise LLM rerank = up to 12 LLM calls per search | Cost + latency | Cross-encoder (e.g., bge-reranker) or listwise single call; cache |
| 8 | Golden set has **6** cases, relevance at *document title* level | Metrics are not statistically meaningful | 50–200 labeled questions, chunk-level labels, ablation dense vs BM25 vs hybrid |
| 9 | Indirect prompt injection (malicious text inside uploaded docs) only mitigated by prompting | Retrieved instructions may steer the model | Scan chunks at ingestion, spotlighting/delimiting, tool-permission limits |
| 10 | Injection classifier fails open | Bypass when classifier is down | Config flag for fail-closed in high-risk tenants |
| 11 | PII regex only (no names/addresses) | Partial redaction | Presidio/NER |
| 12 | Single-replica datastores in K8s | No HA | Managed Postgres/Redis, Qdrant cluster or Qdrant Cloud |
| 13 | CI tests on SQLite, not Postgres; no migration check; images tagged `latest` only | Dialect bugs slip; non-reproducible deploys | Postgres service container, `alembic upgrade head` in CI, tag by commit SHA, add dependency/image scanning |
| 14 | `/metrics` publicly exposed | Information disclosure | Restrict via network policy / separate port |
| 15 | MCP server uses one service-account owner | All MCP users share a scope | Per-client auth (OAuth) for HTTP transport |
| 16 | Embedding batches run sequentially | Slower ingestion for big docs | Bounded concurrency (semaphore) |
| 17 | Frontend bundle > 500 kB | Slower first load | Code-split routes (`React.lazy`) |
| 18 | No live end-to-end run with real provider recorded | Can't claim measured numbers yet | Run demo corpus, record latency/cost/eval metrics |

---

## 11. Question bank with answers

### A. Overview / motivation
1. **What is Cortex?** — see §1.
2. **Who are the users?** Employees searching internal policies/handbooks; admins monitoring cost and quality.
3. **What was the hardest part?** Keeping tenant isolation correct across *two* search engines and through the agent — the owner filter has to be injected server-side into Qdrant and BM25, persisted with conversations, and kept consistent when documents move between knowledge bases.
4. **What would you do differently?** Start with pgvector + Postgres full-text to keep one transactional store until scale demands Qdrant; build the eval set before tuning retrieval.

### B. RAG fundamentals
5. **What is RAG?** Retrieve relevant chunks at query time and put them into the prompt so the model answers from evidence, not memory.
6. **RAG vs fine-tuning?** RAG for changing/private facts + citations + access control; fine-tuning for style/format/behavior. They can be combined.
7. **Why chunk at all?** Embedding models and context windows have limits; smaller focused chunks embed more precisely.
8. **How did you pick 512 tokens / 64 overlap?** Common starting point balancing precision and context; strategy and sizes are configurable so they can be tuned with evals. (Don't claim it was optimized unless you ran the ablation.)
9. **What are embeddings?** Dense vectors where semantic similarity ≈ geometric closeness; we use cosine similarity.
10. **What is HNSW?** Graph-based approximate nearest neighbor index Qdrant uses; trades a little recall for big speed gains.
11. **Why hybrid search?** Dense handles paraphrase; BM25 handles exact tokens (IDs, acronyms). Together they improve recall.
12. **Explain BM25.** Term frequency with saturation (k1), length normalization (b), weighted by IDF — rare terms matter more.
13. **Explain RRF and why k=60.** Sum of `1/(k+rank)` across lists; uses ranks so scales don't need calibration; k=60 is the standard value from the original paper that dampens the dominance of top ranks.
14. **Why rerank?** First-stage retrieval optimizes recall; reranker optimizes precision of the final 5 that go to the LLM.
15. **Bi-encoder vs cross-encoder?** Bi-encoder embeds query/doc separately (fast, indexable); cross-encoder reads both together (accurate, slow) — used for reranking. I currently use an LLM as the pointwise reranker; a cross-encoder is a cheaper upgrade.
16. **What is query rewriting?** Converts a follow-up ("and for contractors?") into a standalone search query using chat history.
17. **How do you handle "no answer in docs"?** Prompt instructs the model to say the evidence is insufficient; the pipeline returns a "couldn't find" response when retrieval is empty.
18. **How do you control context size?** `build_context` stops adding chunks at 6,000 tokens; history trimmed to 3,000 tokens.
19. **Lost-in-the-middle?** LLMs attend less to middle context; reranking puts the best chunks first and limits to top 5.

### C. Agent / LangGraph
20. **Why an agent and not a fixed chain?** The model can skip search for small talk, use a calculator, or search multiple times for multi-part questions.
21. **How do you stop infinite loops?** `MAX_TOOL_CALLS = 6` budget + guard node + routing functions.
22. **What tools exist?** `knowledge_search`, `calculator` (AST-restricted, no `eval`), `knowledge_base_stats`.
23. **Why AST calculator instead of `eval`?** `eval` executes arbitrary code; the AST walker only allows numeric literals and whitelisted operators.
24. **How is the user ID passed to tools safely?** LangGraph `InjectedState` — hidden from the model's tool schema, filled from server state.
25. **What is MCP and why add it?** Model Context Protocol: a standard for exposing tools/resources to any AI client; reuses the same retrieval without coupling clients to Cortex internals.

### D. Backend / API
26. **Why FastAPI async?** Most latency is network I/O (LLM, DB, Qdrant); async lets one worker serve many concurrent requests.
27. **How does streaming work?** `/chat/stream` returns an `EventSourceResponse` (`text/event-stream`); `ChatService.stream` yields named events (tokens, then citations/conversation info). Domain errors and unexpected failures are sent as an `error` event instead of breaking the connection silently.
28. **SSE vs WebSockets?** SSE is one-way server→client over HTTP, simpler, proxy-friendly, auto-reconnect — enough for token streaming.
29. **Why a service layer and repositories?** Keeps routes thin, business rules testable, SQL in one place.
30. **How are errors mapped?** Domain exceptions (`AuthError` 401, `PermissionDenied` 403, `NotFound` 404, `Conflict` 409, `PayloadTooLarge` 413, `UnsupportedMediaType` 415, `RateLimited` 429, `UpstreamAIError` 502) → one handler in `main.py`.
31. **How do you prevent duplicate uploads?** SHA-256 of content; unique constraint `(owner, kb, hash)`.
32. **What happens if the LLM provider is down?** Retries with backoff on transient errors → 502 with friendly message; ingestion marks document `failed` with error; spans show which dependency failed.
33. **Explain the rate limiter.** §7. Sliding window via Redis ZSET; fail-open trade-off.
34. **Why fail open?** Availability of the API matters more than strict limits if Redis blips; for abuse-sensitive endpoints you'd fail closed.

### E. Data / storage
35. **Why two databases?** Postgres = transactions/source of truth; Qdrant = fast filtered ANN. Cost: dual-write consistency.
36. **Why not just pgvector?** Valid choice for smaller scale; Qdrant gives better filtered-HNSW performance and vector-specific features. ADR 0001 records the trade-off.
37. **How do you keep them consistent?** Chunk ID = point ID; re-index rebuilds Qdrant from Postgres; compensating restore on move failure; outbox/reconciler is the next step.
38. **How do migrations work?** Alembic, revisions 0001–0004 (initial, content hash, knowledge bases, conversation KB scope).

### F. Security
39. **How do you prevent user A seeing user B's data?** §8 — server-injected owner filters in both engines + ownership checks in services.
40. **What's prompt injection? Direct vs indirect?** Direct = user tries to override instructions; indirect = instructions hidden inside retrieved documents. Cortex blocks direct via regex + classifier; indirect is mitigated by prompting retrieved text as data (open gap #9).
41. **JWT pros/cons?** Stateless and scalable; but revocation is hard → rotation + `jti` denylist (gap #1).
42. **Where are secrets?** Env vars / K8s Secrets; never in code; prod refuses defaults.
43. **PII handling?** Regex redaction before sending to the LLM; NER for names is a planned upgrade.

### G. Evaluation and quality
44. **How do you know answers are good?** Retrieval metrics on a golden set + LLM-judge faithfulness + manual review; store each run to watch trends.
45. **Define precision@k, recall@k, MRR, hit rate.** Fraction of top-k that's relevant; fraction of relevant items found in top-k; average of 1/rank of first relevant; % of queries with ≥1 relevant in top-k.
46. **Is LLM-as-judge reliable?** Useful for regression signals; biased and noisy — calibrate against human labels, keep temperature 0, use a different/stronger judge model.
47. **What results did you get?** Be honest: the harness exists; the current golden set is small (6 cases). Quote numbers only after running on a real corpus.

### H. Scale and production
48. **10× users?** Scale API pods (HPA), workers by queue depth, Qdrant cluster/sharding, replace per-query BM25, cache embeddings for repeated queries, connection pooling.
49. **1M documents?** Qdrant sharding + quantization, Postgres partitioning of chunks, GIN full-text, batch/parallel embedding with rate-limit-aware concurrency.
50. **Reduce cost?** Smaller embedding dims, cross-encoder instead of LLM rerank, skip query rewrite for first turns, semantic caching, cheaper model for classifier/rewrite.
51. **Reduce latency?** Parallel dense+BM25 (already), stream tokens (already), cheaper reranker, cache, keep context small.
52. **How would you add team sharing?** Workspace + membership tables with roles; derive allowed workspace IDs server-side and put them in the Qdrant/BM25 filter (`MatchAny`).
53. **How would you monitor in production?** p95 latency per operation, error rates per dependency, queue depth, ingestion failure rate, cost per user/day, eval trend, user feedback (thumbs up/down).

### I. Behavioral
54. **A bug you found and fixed?** The rate limiter keyed on the token's last 24 characters, so any random bearer string created a fresh bucket — fixed to use the verified user ID or IP.
55. **A trade-off you made?** Fail-open classifier and rate limiter: chose availability, documented how to flip to fail-closed.
56. **What did you learn?** Retrieval quality and authorization matter more than the model choice; measure before tuning.

---

## 12. How to answer when you don't know

- "In the current version I handled X like this; for that requirement I would …" — tie it to an existing seam (provider seam, retriever filters, outbox).
- Never invent metrics. Say "I built the evaluation harness; on a 6-question smoke set it runs end to end; the next step is a larger labeled set."
- Distinguish *implemented*, *designed*, and *future* clearly.

---

## 13. Resume bullets

- Built **Cortex**, a multi-user RAG knowledge assistant (FastAPI, React, LangGraph, PostgreSQL, Qdrant, Redis/arq) delivering streamed, cited answers over private documents.
- Designed **hybrid retrieval** (dense vectors + BM25 fused with Reciprocal Rank Fusion, LLM reranking, conversation-aware query rewriting) with **server-enforced tenant isolation** across both search engines.
- Implemented **asynchronous ingestion** with four chunking strategies, duplicate detection via content hashing, retries, and re-indexing from the relational source of truth.
- Added **layered AI guardrails** (prompt-injection heuristics + classifier, PII redaction, streaming system-prompt-leak moderation) and a tool-budgeted LangGraph agent with a sandboxed calculator.
- Built an **evaluation harness** (precision/recall@k, MRR, hit rate, LLM-judge faithfulness) and **observability** (OpenTelemetry spans, structured logs, per-call token/latency/cost tracking, admin dashboard).
- Shipped with **Docker, Kubernetes (HPA), GitHub Actions CI**, and an **MCP server** exposing retrieval to external AI clients.

Add numbers (e.g., "hit-rate@5 of X on N questions", "p95 latency Y s") only after measuring.

---

## 14. 5-day mastery plan

| Day | Do this |
|---|---|
| 1 | Read §1–6; draw the ingestion and chat diagrams from memory |
| 2 | Read `chat_service.py`, `agents/graph.py`, `agents/tools.py`, `ai/rag/retriever.py`; trace one request |
| 3 | Read chunking, BM25, reranker, guardrails; explain each in 60 seconds aloud |
| 4 | Run the stack, upload sample docs, do the demo, run evals, note real numbers |
| 5 | Answer all §11 questions aloud; practice §10 gaps as "what I'd improve next" |
