# Scenario 5: Hybrid RAG (Full-Text + pgvector + Reranker), Safe Semantic Cache & Automated LLM Evals

![Hosting: AKS + Istio](https://img.shields.io/badge/Hosting-AKS_%2B_Istio-326CE5)
![Models: open-weight (vLLM CPU)](https://img.shields.io/badge/Models-open--weight_(vLLM_CPU)-1a7f37)
![RAG: Hybrid + Reranker](https://img.shields.io/badge/RAG-Hybrid_%2B_Reranker-336791)
![Cache: Semantic Cache](https://img.shields.io/badge/Cache-Semantic_Cache-00897B)
![LLMOps: Automated Evals](https://img.shields.io/badge/LLMOps-Automated_Evals-F46800)
![Scope: design](https://img.shields.io/badge/Scope-design-orange)

> Design only. Extends the Scenario 4 cluster (`aks-ai-scenario-4`): in-cluster
> open-weight models, `pgvector`, Istio, LiteLLM, MCP, and OpenTelemetry.

## Goal

Scenario 4 proved the platform plumbing, but its RAG answers come from
vector-only search over a few hard-coded paragraphs, and it is tested only with
HTTP smoke tests. Scenario 5 makes RAG quality **measurable** and **improvable**:

1. **Ingest a real corpus** with heading-aware chunking and versioned indexes.
2. **Retrieve with hybrid search** (vector + full-text), fused with RRF and
   refined by a cross-encoder reranker.
3. **Cache answers safely** for paraphrased questions without serving wrong or
   stale answers.
4. **Evaluate automatically**, separating deterministic retrieval metrics from
   LLM-judged answer metrics, and block regressions with a quality gate.

| Area | Scenario 4 | Scenario 5 |
| --- | --- | --- |
| Corpus | 3 hard-coded paragraphs | This repository's scenario READMEs/FAQs, chunked and versioned |
| Retrieval | Vector-only (`<=>`) | **Vector + Postgres full-text, fused with RRF** |
| Ranking | Top-3 by vector similarity | **Cross-encoder reranker** (top 10 → top 3, with a score floor) |
| Caching | Exact-match Redis (`ttl: 300`) | **Semantic cache in `pgvector`**, scoped and versioned |
| Testing | HTTP smoke tests | **Retrieval metrics + judged answer metrics + regression gate** |
| Tracing | One span per service call | **Per-stage RAG spans** (cache, dense, sparse, RRF, rerank, generate) |

## Architecture

![Scenario 5 Architecture: Hybrid RAG, Reranker, Semantic Cache & Automated Evals](architecture.png)

```text
Ingestion (on demand):
  Repo markdown --> Heading-aware chunker --> TEI embed (bge-small, 384d)
                --> rag_chunks (pgvector HNSW + tsvector GIN, index_version N)

Online path (Planner -> A2A -> Specialist -> MCP hybrid_rag_search):
  1. Semantic cache lookup  (same team + same index_version + similarity + term check)
       hit  --> return cached answer
       miss --> 2. Dense search (pgvector, top 20)  +  Sparse search (full-text, top 20)
                3. Reciprocal Rank Fusion          --> top 10
                4. Reranker (TEI /rerank)           --> top 3, drop below score floor
                5. Guardrail scan of chunks         --> block indirect prompt injection
                6. LiteLLM --> vLLM (Qwen2.5 / SmolLM2) --> answer with [source] citations
                7. Post-call guardrail --> store in semantic cache --> return

Evaluation (Kubernetes Job, run-evals.ps1):
  Phase 1: generators up    --> run golden dataset, store answers + retrieved chunk IDs
  Phase 2: generators to 0  --> Phi-3.5-mini judge up --> score answers --> judge to 0
  Phase 3: compare to baseline run --> PASS / FAIL --> PostgreSQL + Prometheus --> Grafana
```

## 1. Ingestion & Index Versioning

Retrieval quality depends heavily on what is indexed and how it is split.

- **Corpus:** This repository's scenario READMEs and FAQs. They contain both
  conceptual explanations and exact identifiers (`AADSTS700016`,
  `VLLM_CPU_KVCACHE_SPACE`, `pe-cosmos-s3`), which makes the vector-vs-hybrid
  comparison meaningful.
- **Chunking:** Split on markdown headings, then into ~300-token chunks with
  ~50-token overlap. `bge-small-en-v1.5` truncates at 512 tokens, so larger
  chunks would silently lose content.
- **Chunk metadata:** `doc_path`, `heading_path`, `chunk_index`,
  `content_hash`, `doc_version`, `embedding_model`, `index_version`, and
  `allowed_teams`.
- **Incremental updates:** Unchanged chunks (same `content_hash`) are skipped;
  chunks from deleted or edited sections are removed.
- **Index versioning:** Changing the chunking, embedding model, or HNSW settings
  builds a new `index_version` alongside the old one. Queries read only the
  active version, so old and new vectors are never mixed, and switching
  versions also invalidates the semantic cache.

## 2. Hybrid Retrieval & Reranking

- **Why vector-only fails:** Embeddings capture meaning but blur exact tokens.
  A query for `AADSTS700016` can retrieve generically similar authentication
  text instead of the chunk containing that exact code.
- **Dense search:** `pgvector` HNSW (`m=16`, `ef_construction=64`,
  `ef_search` tunable), top 20.
- **Sparse search:** PostgreSQL full-text search, using a generated `tsvector`
  column with a GIN index, `websearch_to_tsquery`, and `ts_rank_cd`, top 20.
  - This is **not BM25**. `ts_rank_cd` lacks BM25's IDF weighting and
    term-frequency saturation. It still provides exact-token matching, which is
    what hybrid search needs here. True BM25 is available through ParadeDB
    `pg_search` as an optional upgrade.
- **Reciprocal Rank Fusion (RRF):** `score = Σ 1 / (60 + rank)` across both
  lists. RRF uses ranks rather than raw scores, so incompatible score scales
  (cosine distance vs. text rank) do not need normalizing.
- **Cross-encoder reranker:** A second TEI deployment serves
  `BAAI/bge-reranker-base` through TEI's `/rerank` endpoint. It reads each
  (query, chunk) pair together and re-scores the top 10 down to the top 3.
- **Score floor:** If no chunk clears the minimum rerank score, the agent
  answers "I don't know" instead of generating from weak context. This is what
  makes refusals on unanswerable questions measurable.
- **Team filtering:** Both searches filter on `allowed_teams`, so a team only
  retrieves documents it is allowed to see.

## 3. Safe Semantic Cache

A semantic cache returns a stored answer for a *similar* question. Similar is
not the same as equivalent, so the cache needs safeguards.

- **Storage:** A `semantic_cache` table in `pgvector`. The Scenario 4 Redis
  image (`redis:7-alpine`) has no vector search; Redis remains in use for
  LiteLLM rate limits and exact-match caching.
- **Lookup conditions:** A cached answer is returned only when all of these hold:
  1. Same `team_id` (prevents cross-team leakage).
  2. Same active `index_version` (prevents stale answers after re-ingestion).
  3. Cosine similarity at or above a threshold calibrated on the eval
     dataset (starting at `0.95`).
  4. No conflicting key terms: differing numbers, error codes, or
     opposites such as `enable`/`disable` force a miss. Embeddings often rate
     "How do I enable X?" and "How do I disable X?" as near-identical.
- **Writes:** Only answers that passed the post-call guardrail and include
  valid citations are cached, with a 24-hour expiry.
- **Metrics:** Cache hits, misses, and false hits (measured during evals).

## 4. Automated Evaluation & Quality Gate

### Golden dataset
About 60 versioned cases in `evals/golden.jsonl`, written against the ingested
corpus:

| Type | Count | Tests |
| --- | --- | --- |
| Conceptual questions | 20 | Semantic retrieval and answer quality |
| Exact-identifier questions | 15 | Where hybrid search should beat vector-only |
| Unanswerable questions | 10 | Correct refusal instead of hallucination |
| Cache pairs (paraphrase / near-miss) | 15 | Cache hits when equivalent, misses when not |

Each case lists its expected source chunks or documents, so retrieval can be
scored without an LLM.

### Metrics
**Retrieval metrics (deterministic, no LLM):** compare vector-only, full-text
only, hybrid, and hybrid + rerank on the same queries.
- **Recall@3:** Was an expected chunk among the 3 passed to the model?
- **MRR@10:** How high was the first relevant chunk ranked?
- **nDCG@10:** How well was the whole ranking ordered?

**Answer metrics:**
- **Faithfulness (judged):** Is every claim supported by the retrieved chunks?
- **Answer relevance (judged):** Does the answer address the question?
- **Citation accuracy (deterministic):** Does every cited `[source]` exist in
  the retrieved set?
- **Refusal accuracy (deterministic):** Did unanswerable questions get
  "I don't know" and answerable ones get answers?
- **Cache safety (deterministic):** Paraphrase pairs hit; near-miss pairs must
  never hit.

### Judge: `microsoft/Phi-3.5-mini-instruct`
- A 3.8B, MIT-licensed model from a different family than the generators
  (`Qwen2.5`, `SmolLM2`). This **reduces** self-preference bias but does not
  eliminate it, and a small judge can still be wrong.
- Runs with temperature 0 and must return JSON (`score`, `reason`).
- **Calibration:** About 20 answers are labeled by hand. The judge's scores are
  trusted for gating only if it agrees with those labels at least 80% of the
  time. Otherwise, judged metrics are reported but do not block.

### Running on a 20-vCPU subscription
The model node is already 85% CPU-requested, and the subscription uses 16 of
20 vCPUs, so the judge cannot run alongside the generators. `run-evals.ps1`
runs evals as a Kubernetes Job in phases:
1. **Generate:** With generators running, answer every golden question and
   store answers, retrieved chunk IDs, and scores.
2. **Judge:** Scale `vllm-capable` and `vllm-fast` to 0, start the judge,
   score stored answers, then scale the judge to 0.
3. **Restore and report:** Scale generators back up, compute the gate, and
   publish results.

Generation is paused during phase 2. This trades availability for zero extra
cost, which suits a lab but not a production cluster.

### Quality gate
- **Config fingerprint:** Every run records the prompt version, generator
  model, embedding model, reranker, `index_version`, chunking settings, cache
  threshold, and dataset version, so results can be reproduced and compared.
- **Baseline comparison:** A run fails if any metric drops more than 0.05 from
  the last accepted baseline. With about 60 cases, a fixed absolute threshold
  alone would be too noisy.
- **Hard floors:** Refusal accuracy ≥ 0.90, citation accuracy ≥ 0.95, and
  **zero** cache false hits.
- **Output:** Per-case results in PostgreSQL (`eval_runs`, `eval_results`),
  summary metrics in Prometheus, and trends in Grafana.

## 5. Integration with Scenario 4

- **MCP tool:** Add `hybrid_rag_search` to `mcp-infra-tools`. Keep
  `pgvector_rag_search` as the vector-only baseline for comparison.
- **Indirect prompt injection:** The Specialist Agent sends retrieved chunks
  through the guardrail before generation, closing the Scenario 4 gap where
  only the Planner's user input was scanned.
- **Tracing:** OpenTelemetry spans for `rag.cache_lookup`, `rag.dense`,
  `rag.sparse`, `rag.rrf`, `rag.rerank`, and `llm.generate`. Spans record chunk
  IDs and scores, not chunk text.
- **Istio:** `AuthorizationPolicy` allows the reranker to be called only by
  `mcp-server`, and the judge only by `eval-runner`.

## Acceptance Criteria

1. **Ingestion:** Re-running ingestion on unchanged files writes zero new
   chunks; editing one section re-embeds only that section's chunks.
2. **Hybrid beats vector-only:** On exact-identifier questions, hybrid + rerank
   has higher Recall@3 than vector-only.
3. **Reranker adds value:** Hybrid + rerank has higher MRR@10 than hybrid
   without reranking.
4. **Refusals:** Unanswerable questions return "I don't know" with refusal
   accuracy ≥ 0.90.
5. **Cache safety:** Paraphrase pairs hit the cache; near-miss pairs and
   requests from a different team never hit.
6. **Judge calibration:** Agreement with hand labels is reported, and judged
   metrics gate only if agreement is ≥ 80%.
7. **Quality gate:** Deliberately degrading the system (for example, disabling
   reranking or the score floor) causes the gate to fail.
8. **Tracing:** A Jaeger trace shows separate spans for each RAG stage.

## Out of Scope (Future Scenarios)

- **Production feedback loop:** User ratings and sampling of production traces
  into new eval cases.
- **Query rewriting / multi-query retrieval:** Adds an extra LLM call per
  request, which is costly on CPU.
- **True BM25:** ParadeDB `pg_search`.
- **CI system integration:** Triggering `run-evals.ps1` from GitHub Actions on
  pull requests.
