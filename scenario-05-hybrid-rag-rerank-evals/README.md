# Scenario 5: Hybrid RAG (BM25 + pgvector + Reranker), Semantic Cache & Automated LLM Evals

![Hosting: AKS + Istio](https://img.shields.io/badge/Hosting-AKS_%2B_Istio-326CE5)
![Models: open-weight (vLLM CPU)](https://img.shields.io/badge/Models-open--weight_(vLLM_CPU)-1a7f37)
![RAG: Hybrid + Reranker](https://img.shields.io/badge/RAG-Hybrid_%2B_Reranker-336791)
![Cache: Semantic Cache](https://img.shields.io/badge/Cache-Semantic_Cache-00897B)
![LLMOps: Automated Evals](https://img.shields.io/badge/LLMOps-Automated_Evals-F46800)
![Scope: design](https://img.shields.io/badge/Scope-design-orange)

> Design only. Extends the Scenario 4 in-cluster AKS + open-weight + `pgvector`
> platform to solve **retrieval accuracy**, **semantic caching**, and
> **automated LLM quality evaluation (LLM-as-a-Judge)**.

## Goal

Scenarios 3 and 4 proved the infrastructure plumbing (private networking,
governance, MCP, A2A, tracing), but relied on **vector-only search**,
**exact-match caching**, and **manual testing**. Scenario 5 adds two production
LLMOps pillars:

1. **Hybrid RAG + Cross-Encoder Reranking + Semantic Caching:**
   - Combine **dense vector search** (`pgvector` HNSW) with **sparse keyword
     search** (PostgreSQL `tsvector` / GIN) using **Reciprocal Rank Fusion (RRF)**
     so exact error codes, identifiers, and acronyms are never missed.
   - Re-score top-10 RRF candidates with an in-cluster **Cross-Encoder
     Reranker** to pass only the top-3 highest-precision chunks to the LLM.
   - Replace exact-match-only caching with **semantic caching** (returning
     cached answers for paraphrased questions above a cosine similarity threshold).
2. **Automated LLM Evals & Quality Gates:**
   - Run an in-cluster **Eval Runner** against a versioned **Golden Dataset**
     to A/B compare `Vector-Only` vs. `Hybrid + Rerank`.
   - Score **Context Recall**, **Faithfulness (Groundedness)**, and **Answer
     Relevance** via an **independent open-weight LLM-as-a-Judge**
     (**`microsoft/Phi-3.5-mini-instruct`**, 3.8B, MIT—different model family
     from `Qwen2.5`/`SmolLM2` to avoid self-preference bias), export metrics to
     **Grafana**, and enforce a **pass/fail quality gate** before promoting
     prompt/model changes.

| Area | Scenario 4 | Scenario 5 |
| --- | --- | --- |
| Retrieval | Dense vector search only (`<=>`) | **Hybrid (`pgvector` + `tsvector` BM25) + RRF** |
| Filtering | Top-3 raw similarity | **Cross-Encoder Reranker** (Top-10 → Top-3) |
| Caching | Exact-match Redis cache (`ttl: 300`) | **Semantic Cache** (vector similarity `>= 0.94`) |
| Testing | Plumbing smoke tests (`HTTP 200/400/429`) | **Automated Evals (Recall, Faithfulness, Relevance) + Quality Gate** |
| Dashboards | Latency, TTFT, TPM, guardrail blocks | **+ Retrieval Recall, Faithfulness Score, Semantic Cache Hit Rate** |

## Architecture

![Scenario 5 Architecture: Hybrid RAG, Reranker, Semantic Cache & Automated Evals](architecture.png)

```text
Online Path:
  User --> RAG API
             |-- 1. Semantic Cache (embed query -> similarity >= 0.94?)
             |        |-- Hit  --> Instant cached answer (<50ms)
             |        +-- Miss --> 2. Hybrid Search (PostgreSQL 16)
             |                        |-- Dense: pgvector HNSW (bge-small-en-v1.5, 384d)
             |                        |-- Sparse: tsvector + GIN (exact keywords/codes)
             |                        +-- Merge via Reciprocal Rank Fusion (Top 10)
             |                     3. Cross-Encoder Reranker (Top 10 -> Top 3)
             |                     4. LiteLLM -> vLLM (Qwen2.5 / SmolLM2) -> Cache & Return

Offline / CI Eval Path:
  Golden Dataset --> Eval Runner (A/B: Vector-Only vs Hybrid+Rerank)
                       |-- Judge: Phi-3.5-mini-instruct (3.8B, independent family)
                       |-- Scores Context Recall, Faithfulness, Answer Relevance
                       |-- Exports to PostgreSQL + Prometheus -> Grafana Quality Dashboard
                       +-- Enforces Quality Gate (Pass >= 0.80 / Fail)
```

## Two Core Pillars

### 1. Hybrid RAG, Cross-Encoder Reranking & Semantic Cache
- **Why Vector-Only Fails:** Pure embedding search can miss exact error codes
  (e.g., `AADSTS700016`, `HTTP 429`), environment variables (`VLLM_CPU_KVCACHE_SPACE`),
  or resource names (`pe-cosmos-s3`). Adding PostgreSQL `tsvector` + `GIN`
  keyword search and fusing rankings with **Reciprocal Rank Fusion (RRF)** gives
  both semantic understanding and exact-match recall.
- **Cross-Encoder Reranker (`reranker` service):**
  - Bi-encoders (`bge-small-en-v1.5`) embed query and chunk separately (fast,
    approximate). A Cross-Encoder (`BAAI/bge-reranker-base` or
    `cross-encoder/ms-marco-MiniLM-L-6-v2` on CPU) reads `(query, chunk)`
    together to produce accurate relevance scores, filtering out noisy chunks
    before LLM generation.
- **Semantic Cache (`semantic_cache`):**
  - Embeds incoming questions and checks cached `(query_embedding, answer)`
    entries. If `cosine_similarity >= 0.94`, returns the cached response
    immediately—saving CPU inference time even for rephrased questions.

### 2. Automated LLM Evals & Quality Gates
- **Golden Dataset (`eval_dataset`):**
  - Versioned Q&A pairs covering semantic questions, exact-keyword lookups
    (designed to show where Hybrid+Rerank beats Vector-Only), and unanswerable
    questions (to test hallucination refusal).
- **Eval Runner (`eval-runner`) & Independent Judge (`Phi-3.5-mini-instruct`):**
  - Uses **`microsoft/Phi-3.5-mini-instruct`** (3.8B, MIT, ungated) rather than
    `Qwen2.5-0.5B` as the judge so grading has stronger reasoning and zero
    self-preference bias toward the generator models (`SmolLM2`/`Qwen2.5`), while
    still fitting in `~8–10 GiB` RAM (`bfloat16`) on a `Standard_D8s_v3` CPU node.
  - **Context Recall:** Did the top-3 retrieved chunks contain the expected
    `[source]` document?
  - **Faithfulness (Groundedness):** Does the `Phi-3.5-mini` judge verify
    that every claim in the answer is supported by the retrieved context?
  - **Answer Relevance:** Does the response directly answer the user's prompt?
- **Quality Gate & Grafana Dashboard:**
  - Exposes `eval_context_recall`, `eval_faithfulness_score`,
    `eval_relevance_score`, and `semantic_cache_hits_total` to Prometheus/Grafana,
    and fails the eval job (`exit 1`) if scores fall below threshold (`0.80`).

## Acceptance Criteria for Implementation

1. **Hybrid beats Vector-Only:** On exact-code/keyword queries in the golden
   dataset, `Hybrid + Rerank` achieves higher Context Recall than `Vector-Only`.
2. **Reranker precision:** Cross-Encoder reranking promotes the ground-truth
   chunk into the top-3 passed to the LLM and logs rerank scores/latency.
3. **Semantic Cache hit:** Asking a paraphrased version of a previously answered
   question returns a semantic cache hit (`<100ms`, zero vLLM inference).
4. **Automated Eval & Quality Gate:** Running the eval suite produces scored
   `Recall`, `Faithfulness`, and `Relevance` results in PostgreSQL/Grafana, and
   deliberately degrading context/prompting triggers a Quality Gate failure.
