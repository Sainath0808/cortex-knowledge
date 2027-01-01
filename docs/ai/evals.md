# Evaluation Strategy

"If you can't measure it, you can't improve it" applies doubly to RAG: chunking, top_k,
reranking, prompts, and models all interact. Evals turn tuning from vibes into engineering.

## Golden dataset (ai/evals/datasets/golden.jsonl)
Query → relevant document titles (+ expected answer keywords). The bundled set contains
six sample questions; the current runner does not check the expected-answer keywords.
Replace or extend it with representative, labeled questions before drawing conclusions.

## Retrieval metrics (ai/evals/retrieval_metrics.py)
- **precision@k** — how much of what we retrieved is relevant (context quality).
- **recall@k** — how much of what's relevant we retrieved (missed evidence).
- **MRR** — how high the first relevant hit ranks (matters because context is packed
  most-relevant-first).
- **hit_rate@k** — did we get at least one relevant chunk (floor metric).

## Generation metrics (ai/evals/llm_judge.py)
LLM-as-judge **faithfulness** (1–5): are the answer's claims supported by the retrieved
context? Judge scores are noisy — use them as *regression signals across versions* (prompt v1
vs v2, chunk 512 vs 256), not absolute truth. Temperature 0, JSON-forced output.

## Run from the admin UI

1. Upload and index the sample's required documents as the admin. The Dashboard lists
   missing titles; filenames may include a supported extension such as `.pdf` or `.txt`.
   The contents must match the sample questions; matching filenames alone do not prove this.
2. Open **Dashboard → Evaluation runs**, choose **Retrieval only** or **Retrieval and
   faithfulness**, then select **Run evaluation**.
3. The worker processes the job; the UI polls and shows its status and results. The run
   searches the signed-in admin's documents across all their knowledge bases. It does
   not search other users' documents or filter to the selected knowledge base.

The built-in sample is the only UI dataset; custom dataset upload is not supported.
Retrieval uses embeddings, while a full run additionally calls generation and judge models.
Provider calls may incur costs.

## CLI workflow

Set `EVAL_OWNER_ID` to the corpus owner's UUID, then run:

```
python -m ai.evals.run_evals             # full run
python -m ai.evals.run_evals --skip-generation   # fast retrieval-only
```
Each run is stored in the `eval_runs` table (metrics + dataset size) and visible at
`GET /api/v1/admin/evals`. UI jobs also store status and the initiating owner.
Document-level retrieval metrics deduplicate retrieved chunks from the same document;
supported filename extensions are ignored when matching the sample titles.
The admin Dashboard also shows recent run metrics and estimated LLM calls, tokens, cost,
and latency. Usage can be filtered to 7, 30, or 90 days and is grouped by operation/model.
Costs are estimates based on the configured model price table, not provider invoices.

## What triggers an eval run
- Any change to chunking parameters, embedding model, retrieval top_k, rerank strategy,
  or the RAG/agent prompts (all versioned).
- CI can run retrieval evals against a seeded test index (generation evals cost money —
  run on demand / nightly).
