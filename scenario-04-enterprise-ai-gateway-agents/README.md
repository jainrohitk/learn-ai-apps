# Scenario 4: Enterprise AI Gateway, Self-Hosted Open-Weight Models, Agents (MCP + A2A) & Observability

> Design only. Extends the Scenario 3 AKS cluster (`aks-ai-scenario-3`, `eastus`)
> with **self-hosted open-weight models** running inside AKS (no external AI
> Foundry APIs), enterprise gateway governance, in-cluster safety guardrails,
> MCP + A2A agentic workflows, and full OpenTelemetry observability.

## Goal

Build a **100% self-contained enterprise AI platform inside AKS** where even
LLM inference, embeddings, and safety guardrails run on **open-weight models**
in your own cluster—combining:
1. **Self-hosted open-weight inference:** `vLLM` (CPU) serving **Qwen2.5** and
   **SmolLM2**, plus an in-cluster **embeddings** server (`bge-small-en-v1.5`)
   backed by Azure Disk PVCs.
2. **End-to-end observability:** OpenTelemetry distributed traces (**Jaeger**),
   **Prometheus + Grafana** metrics (TTFT, tokens/sec, vLLM queue depth, agent
   steps, guardrail blocks), and structured **audit logs**.
3. **In-cluster guardrails & safety:** Pre-call/post-call **Prompt Injection
   detection**, **PII redaction** (Presidio / regex), and **toxicity/content
   filtering**—zero external AI safety APIs.
4. **MCP Gateway & A2A:** An internal **Model Context Protocol (MCP)** tool server
   governed by LiteLLM, plus **Agent-to-Agent (A2A)** collaboration with unified
   trace/cost correlation.
5. **Policies, Teams & Tag-Based Routing:** Multi-team budgets (`30d` resets),
   per-team model/tool allowlists, and **tag-based routing** (`fast-only`,
   `capable-only`, `strict-pii`).

| Area | Scenario 3 | Scenario 4 |
| --- | --- | --- |
| Models | Managed Foundry (`gpt-5.4-nano`, `gpt-4o`, `text-embedding-3-small`) | **Self-hosted open-weight models in AKS** (**Qwen2.5**, **SmolLM2**, **BGE-small**) |
| Callers | 2 static RAG apps | **Planner + Specialist Agents (A2A)** across **2 Teams** |
| Tooling | Direct app-to-Cosmos RAG | **MCP Server behind LiteLLM MCP Gateway** |
| Routing | Complexity + multi-region pool | **Tag-based model/policy routing** + `context_window_fallbacks` |
| Safety | NetworkPolicy + RBAC only | **In-cluster Prompt Injection + PII Redaction + Content Guardrails** |
| Governance | Per-key RPM & total budget | **Organizations/Teams, 30d budgets, model & tool ACLs** |
| Observability | Pod logs + raw `/metrics` | **OTel Collector + Jaeger + Prometheus + Grafana + Audit Logs** |

## Architecture

![Scenario 4 Architecture: Self-Hosted Open-Weight Models, Agents, Guardrails & Observability](architecture.png)

```text
Browser (port-forward)
   |
   v
Triage / Planner Agent (Team A Key) -- A2A (shared trace_id) --> Specialist RAG Agent (Team B Key)
   |                                                                    |
   +----------------------------------+---------------------------------+
                                      |
                                      v
                    LiteLLM Enterprise Gateway (HPA 2-5 Pods)
                      |-- 1. Guardrails: In-Cluster Prompt Injection + PII Redact
                      |-- 2. Policy: Team Budget + Model/Tool Allowlist + Audit Log
                      |-- 3. Router: Tag-Based Routing + Auto Router + Fallbacks
                      |-- 4. MCP Gateway: Tool Auth + Execution Tracing
                      |
       +--------------+---------------+----------------------+
       |                              |                      |
       v                              v                      v
 OTel Collector                Internal MCP Server    Model Node Pool (AKS)
  |-- Jaeger (Traces)           |-- cosmos_rag         |-- vllm-capable (Qwen2.5-1.5B)
  |-- Prometheus + Grafana      |-- cluster_health     |-- vllm-fast (SmolLM2-360M)
  |-- Audit Logs (PostgreSQL)   |-- spend_summary      |-- tei-embed (bge-small-en-v1.5)
                                      |
                                      v
                             PE: Cosmos DB (eastus2, Serverless + DiskANN)
```

## Four Core Pillars

### 1. Self-Hosted Open-Weight Models on AKS (Zero External LLM APIs)
- **Dedicated CPU Model Node Pool:** `aks-ai-scenario-3` currently runs two
  `Standard_D2s_v3` nodes (2 vCPUs / ~7.3 GiB allocatable each). To host
  open-weight models alongside observability and agents, add a dedicated user
  node pool (e.g., `1–2 × Standard_D8s_v3`, 8 vCPUs / 32 GiB RAM) tainted for
  model workloads.
- **Open-weight model lineup (Apache-2.0 / MIT):**
  - `capable`: **`Qwen/Qwen2.5-1.5B-Instruct`** (or `Qwen2.5-0.5B-Instruct` for
    lighter RAM) on `vLLM` CPU.
  - `fast`: **`HuggingFaceTB/SmolLM2-360M-Instruct`** on `vLLM` CPU.
  - `embed`: **`BAAI/bge-small-en-v1.5`** (384d) on Hugging Face Text
    Embeddings Inference (`TEI`) or `vLLM`—note that switching from 1536d
    Foundry embeddings to 384d uses a dedicated `chunks_384` Cosmos DB container.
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
- **Pre-Call PII Redaction & Prompt Injection Shield:**
  - Run an in-cluster guardrail service (e.g., **Microsoft Presidio** / regex
    PII masking + open-weight prompt-injection/toxicity classifier) as a
    `pre_call` and `post_call` LiteLLM guardrail—keeping all inspection inside
    the cluster with no external API dependency.
- **Policy-Scoped Guardrails:**
  - Enforce strict PII + injection blocking by default (`default_on: true`) on
    agent virtual keys.

### 4. MCP Gateway, A2A, Teams & Tag-Based Routing
- **Internal MCP Server (`mcp-infra-tools`):**
  - Exposes `cosmos_rag_search` (queries Cosmos DB over `pe-cosmos-s3`),
    `cluster_health_summary`, and `spend_summary` behind **LiteLLM's MCP Gateway**
    with per-key tool allowlists and OTel tracing.
- **A2A Multi-Agent Workflow:**
  - **Planner/Triage Agent** delegates sub-tasks to **Specialist RAG Agent** via
    A2A (`/.well-known/agent.json`), propagating `trace_id` and team budget.
- **Multi-Team Governance & Tag-Based Routing:**
  - `team-platform` (`max_budget: $20`, `budget_duration: 30d`) and
    `team-research` (`max_budget: $5`, `budget_duration: 30d`).
  - `enable_tag_filtering: true`: `tags: ["fast-only"]` forces `SmolLM2`,
    `tags: ["capable-only"]` forces `Qwen2.5`, and untagged requests use
    `auto_router/complexity_router` + `context_window_fallbacks`.

## Acceptance Criteria for Implementation

1. **Zero External LLM Calls:** All chat completions, embeddings, and guardrails
   run inside `aks-ai-scenario-3` on open-weight models (`Qwen2.5`, `SmolLM2`,
   `bge-small-en-v1.5`), while Cosmos DB remains private via `pe-cosmos-s3`.
2. **End-to-End OTel Trace:** One prompt to the Planner Agent produces a single
   Jaeger trace spanning Planner → A2A → Specialist Agent → LiteLLM → Guardrail →
   MCP Tool → vLLM.
3. **Grafana Dashboards:** Panels display LiteLLM TTFT, per-team spend,
   guardrail blocks, MCP tool latency, and **vLLM KV-cache / queue metrics**.
4. **Prompt Injection & PII Guardrails:** Jailbreak prompts are blocked
   pre-call; synthetic PII is masked before reaching vLLM.
5. **Tag-Based Routing & Fallbacks:** `tags: ["fast-only"]` hits `SmolLM2`;
   `tags: ["capable-only"]` hits `Qwen2.5`.
6. **MCP & Team Budget Isolation:** Unauthorized keys are denied restricted MCP
   tools; exhausting `team-research`'s budget blocks its keys without affecting
   `team-platform`.
7. **Bypass Prevention:** `NetworkPolicy` blocks agent pods from reaching `vllm-*`
   pods directly.
