# Scenario 4: 100% In-Cluster Enterprise AI Platform (Open-Weight Models, pgvector, Agents & Observability)

![Hosting: AKS + Istio](https://img.shields.io/badge/Hosting-AKS_%2B_Istio-326CE5)
![Models: open-weight (vLLM CPU)](https://img.shields.io/badge/Models-open--weight_(vLLM_CPU)-1a7f37)
![RAG: pgvector](https://img.shields.io/badge/RAG-pgvector-336791)
![Gateway: LiteLLM + MCP + A2A](https://img.shields.io/badge/Gateway-LiteLLM_%2B_MCP_%2B_A2A-635BFF)
![Observability: OTel + Jaeger + Grafana](https://img.shields.io/badge/Observability-OTel_%2B_Jaeger_%2B_Grafana-F46800)
![Scope: implemented lab](https://img.shields.io/badge/Scope-implemented_lab-orange)

> Implemented and verified on `aks-ai-scenario-4` (`eastus`) with AKS Istio add-on,
> **self-hosted open-weight models** running inside AKS (no external AI
> Foundry or Cosmos DB), **`pgvector`** inside PostgreSQL 16, in-cluster safety guardrails,
> MCP + A2A agentic workflows, and full OpenTelemetry observability.

## Goal

Run the entire AI stack inside AKS on CPU nodes:
1. **Self-hosted open-weight inference:** `vLLM` (CPU) serving **Qwen2.5** and
   **SmolLM2**, plus an in-cluster **embeddings** server (`bge-small-en-v1.5`)
   backed by Azure Disk PVCs.
2. **In-cluster Vector DB (`pgvector`):** Reuse PostgreSQL 16 (`pgvector/pgvector:pg16`)
   for **both** LiteLLM governance (keys, budgets, audit logs) and **RAG vector
   search** (HNSW index, 384d).
3. **End-to-end observability:** OpenTelemetry distributed traces (**Jaeger**),
   **Prometheus + Grafana** metrics (TTFT, tokens/sec, vLLM queue depth, agent
   steps, guardrail blocks), and structured **audit logs**.
4. **In-cluster guardrails & safety:** Pre-call/post-call **Prompt Injection
   detection**, **PII redaction** (Presidio / regex), and **toxicity/content
   filtering**.
5. **MCP Gateway & A2A:** An internal **Model Context Protocol (MCP)** tool server
   governed by LiteLLM, plus **Agent-to-Agent (A2A)** collaboration with unified
   trace/cost correlation.
6. **Policies, Teams & Tag-Based Routing:** Multi-team budgets (`30d` resets),
   per-team model/tool allowlists, and **tag-based routing** (`fast-only`,
   `capable-only`).

| Area | Scenario 3 | Scenario 4 |
| --- | --- | --- |
| Models | Managed Foundry (`gpt-5.4-nano`, `gpt-4o`, `text-embedding-3-small`) | **Self-hosted open-weight models in AKS** (**Qwen2.5**, **SmolLM2**, **BGE-small**) |
| Vector DB | Azure Cosmos DB (Private Endpoint) | **In-cluster `pgvector` (`pgvector/pgvector:pg16`)** |
| Callers | 2 static RAG apps | **Planner + Specialist Agents (A2A)** across **2 Teams** |
| Tooling | Direct app-to-Cosmos RAG | **MCP Server behind LiteLLM MCP Gateway** |
| Routing | Complexity + multi-region pool | **Tag-based model/policy routing** + `context_window_fallbacks` |
| Safety | NetworkPolicy + RBAC only | **In-cluster Prompt Injection + PII Redaction + Content Guardrails** |
| Governance | Per-key RPM & total budget | **Organizations/Teams, 30d budgets, model & tool ACLs** |
| Observability | Pod logs + raw `/metrics` | **OTel Collector + Jaeger + Prometheus + Grafana + Audit Logs** |

## Architecture

![Scenario 4 Architecture: 100% In-Cluster Open-Weight Models, pgvector, Agents & Observability](architecture.png)

```text
Browser -- HTTPS (TLS) --> Istio Ingress Gateway (AKS Istio Add-on + LoadBalancer)
                              |-- /         --> Triage / Planner Agent
                              |-- /grafana  --> Grafana (Single Unified UI)
                              |-- /jaeger   --> Jaeger UI
                              |-- /litellm  --> LiteLLM Admin UI

[System Node Pool]  CoreDNS, metrics-server, Azure CNI, istiod (CriticalAddonsOnly)

[User Node Pool: Apps, Gateway, Data & Observability (Istio mTLS STRICT)]
   Triage / Planner Agent (Team A: $20/30d) -- A2A --> Specialist RAG Agent (Team B: $5/30d)
      |                                                           |
      +-----------------------------+-----------------------------+
                                    |
                                    v
                  LiteLLM Enterprise Gateway (HPA 2-5 Pods)
                    |-- 1. Guardrails: In-Cluster Prompt Injection + PII Redact
                    |-- 2. Policy: Team Budget + Model/Tool Allowlist + Audit Log
                    |-- 3. Router: Tag-Based Routing + Auto Router + Fallbacks
                    |-- 4. MCP Gateway: Auth & Audit for 3 Tools
                    |
     +--------------+---------------+-----------------------+
     |                              |                       |
     v                              v                       v
OTel Collector (:4317)       Internal MCP Server     [Model Node Pool: Standard_D8s_v3]
  |-- traces --> Jaeger        (3 Tools)               |-- vllm-capable (Qwen2.5-1.5B)
  |-- metrics -> Prometheus    |-- pgvector_rag_search |-- vllm-fast (SmolLM2-360M)
        |            |         |-- cluster_health_sum  |-- tei-embed (bge-small-en-v1.5)
        +-----+------+         |-- spend_summary       |-- in-cluster guardrail service
              v                      |                      (Presidio + Injection Shield)
           Grafana                   v
    (Single Unified UI)    PostgreSQL 16 + pgvector (4Gi PVC)
```

## Four Core Pillars

### 1. Self-Hosted Open-Weight Models & `pgvector` on AKS
- **Dedicated CPU Model Node Pool:** `aks-ai-scenario-3` currently runs two
  `Standard_D2s_v3` nodes (2 vCPUs / ~7.3 GiB allocatable each), and the
  subscription has 0 quota for modern CUDA GPU VMs (`H100`, `H200`, `A100`, `T4`).
  Add a dedicated CPU user node pool (e.g., `1–2 × Standard_D8s_v3`, 8 vCPUs /
  32 GiB RAM) tainted for model workloads.
- **Open-weight model lineup (Apache-2.0 / MIT):**
  - `capable`: **`Qwen/Qwen2.5-1.5B-Instruct`** (or `Qwen2.5-0.5B-Instruct` for
    lighter RAM) on `vLLM` CPU.
  - `fast`: **`HuggingFaceTB/SmolLM2-360M-Instruct`** on `vLLM` CPU.
  - `embed`: **`BAAI/bge-small-en-v1.5`** — a lightweight, MIT-licensed open-weight
    **text embedding model** (~33M parameters, ~130 MB) that converts text
    chunks and user queries into **384-dimensional vectors** for `pgvector`
    similarity search, running fast on CPU via Hugging Face Text Embeddings
    Inference (`TEI`) or `vLLM`.
- **`pgvector` (`pgvector/pgvector:pg16`):** Replaces plain `postgres:16-alpine`
  so the same PostgreSQL service stores **both** LiteLLM governance tables and a
  `rag_chunks` table with a 384-dimension HNSW vector index.
- **Model cache & isolation:** Each model Pod mounts an Azure Disk PVC to cache
  weights across restarts, sets `enableServiceLinks: false`, and is protected by
  `NetworkPolicy` so agents **cannot** bypass LiteLLM to hit `vllm-*` directly.

### 2. Observability, LLM Tracing, Agent Metrics & Audit Logs
- **Distributed LLM & Agent Tracing (OpenTelemetry → Jaeger):**
  - LiteLLM emits OTel spans (`callbacks: ["otel"]`) covering gateway auth,
    guardrail latency, router selection, and vLLM inference.
  - Planner/Specialist agents propagate W3C `traceparent` across **A2A** calls and
    **MCP** tool invocations so a multi-step agent run appears as **one end-to-end
    trace** in Jaeger.
- **Prometheus + Grafana Dashboards:**
  - Scrape both **LiteLLM `/metrics`** and **vLLM `/metrics`** (`vllm:num_requests_running`,
    `vllm:num_requests_waiting`, KV-cache usage, TTFT, tokens/sec, guardrail
    blocks, and per-team spend).
- **Compliance Audit Logs:**
  - Persist structured audit records (timestamp, `team_id`, `key_alias`,
    `trace_id`, `tags`, selected open-weight model, guardrail verdicts, MCP tool
    calls, token usage) in **PostgreSQL**.

### 3. In-Cluster Guardrails, Prompt Injection & Content Safety
- **How the Guardrail Service Works (`pre_call` & `post_call`):**
  - A lightweight Python service inside AKS combines **Microsoft Presidio** (or
    regex PII detection) with a prompt-injection / toxicity classifier,
    registered in LiteLLM's `guardrails:` config:
    - **`pre_call`:** Scans incoming prompts before they reach `vLLM`—masking
      PII (emails, phone numbers, API tokens) and blocking jailbreak /
      prompt-injection attempts with an explicit guardrail error.
    - **`post_call`:** Scores generated model outputs for unsafe/toxic content
      before returning the response to the agent or user.
- **Policy-Scoped Guardrails:**
  - Enforce strict PII + injection blocking by default (`default_on: true`) on
    agent virtual keys.

### 4. MCP Gateway, A2A, Teams, Budgets & Ingress
- **Internal MCP Server (`mcp-infra-tools`, 3 Tools) + LiteLLM MCP Gateway:**
  - `mcp-infra-tools` exposes **3 MCP tools** inside `ai-lab`:
    1. `pgvector_rag_search` — searches `rag_chunks` in PostgreSQL/`pgvector`.
    2. `cluster_health_summary` — reads sanitized Pod/HPA status in `ai-lab`.
    3. `spend_summary` — queries PostgreSQL for per-team spend and remaining budget.
  - Instead of letting agents call `mcp-infra-tools` directly, the server is
    registered behind **LiteLLM's MCP Gateway**. Agents authenticate to LiteLLM
    with their virtual key, and LiteLLM enforces **tool-level ACLs** (e.g.,
    `team-research` can call `pgvector_rag_search`, while `spend_summary` is
    restricted to `team-platform`), emits OTel spans, and writes audit logs.
- **A2A Multi-Agent Workflow:**
  - **Planner/Triage Agent** delegates sub-tasks to **Specialist RAG Agent** via
    A2A (`/.well-known/agent.json`), propagating `trace_id` and team budget.
- **How Agent Budgets Work (`Organization → Team → Virtual Key`):**
  - Budgets are configured in LiteLLM's PostgreSQL governance layer at the
    **Team** and **Virtual Key** level (using custom per-token cost entries in
    `config.yaml` for self-hosted models):
    - `team-platform` (`max_budget: $20`, `budget_duration: 30d`) → Virtual Key A
      mounted into the **Triage / Planner Agent**.
    - `team-research` (`max_budget: $5`, `budget_duration: 30d`) → Virtual Key B
      mounted into the **Specialist RAG Agent**.
- **Tag-Based Routing & Fallbacks:**
  - `enable_tag_filtering: true`: `tags: ["fast-only"]` forces `SmolLM2`,
    `tags: ["capable-only"]` forces `Qwen2.5`, and untagged requests use
    `auto_router/complexity_router` + `context_window_fallbacks`.
- **AKS Istio Add-on & Ingress Gateway (No `port-forward` or NGINX Required):**
  - Enable the managed **Istio service mesh add-on** on AKS (`az aks mesh enable`)
    and its external **Istio Ingress Gateway** (`az aks mesh enable-ingress-gateway`),
    using Istio `Gateway` + `VirtualService` resources to expose `/` (Planner
    Agent UI), `/grafana`, `/jaeger`, and `/litellm` over HTTPS (TLS).
  - Enable **strict mTLS** (`PeerAuthentication: STRICT`) inside `ai-lab` and
    Istio **`AuthorizationPolicy`** (L7 identity-based rules alongside
    `NetworkPolicy`) so only `litellm`'s `ServiceAccount` can call `vllm-*`
    and `mcp-infra-tools`.

## Acceptance Criteria for Implementation

1. **100% In-Cluster Execution:** All chat completions, embeddings, vector
   search (`pgvector`), and guardrails run inside `aks-ai-scenario-3` with zero
   external LLM or vector DB APIs.
2. **End-to-End OTel Trace:** One prompt to the Planner Agent produces a single
   Jaeger trace spanning Planner → A2A → Specialist Agent → LiteLLM → Guardrail →
   MCP Tool → `pgvector` / vLLM.
3. **Grafana Dashboards:** Panels display LiteLLM TTFT, per-team spend,
   guardrail blocks, MCP tool latency, and **vLLM KV-cache / queue metrics**.
4. **Prompt Injection & PII Guardrails:** Jailbreak prompts are blocked
   pre-call; synthetic PII is masked before reaching vLLM.
5. **Tag-Based Routing & Fallbacks:** `tags: ["fast-only"]` hits `SmolLM2`;
   `tags: ["capable-only"]` hits `Qwen2.5`.
6. **MCP & Team Budget Isolation:** Unauthorized keys are denied restricted MCP
   tools; exhausting `team-research`'s budget blocks its keys without affecting
   `team-platform`.
7. **Bypass Prevention:** `NetworkPolicy` + Istio `AuthorizationPolicy` (mTLS
   `STRICT`) block agent pods from reaching `vllm-*` pods directly.
