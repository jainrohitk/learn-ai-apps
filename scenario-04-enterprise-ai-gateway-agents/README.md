# Scenario 4: Enterprise AI Gateway, Agents (MCP + A2A), Guardrails & Observability

> Design only. Extends the Scenario 3 AKS cluster (`aks-ai-scenario-3`, `eastus`)
> with enterprise gateway governance, safety guardrails, MCP + A2A agentic
> workflows, and full OpenTelemetry observability.

## Goal

Evolve Scenario 3 from a private RAG gateway into an **enterprise AI control plane**
covering:
1. **End-to-end observability:** OpenTelemetry distributed traces (Jaeger),
   Prometheus + Grafana metrics (TTFT, TPM, agent steps, guardrail blocks), and
   structured audit logs.
2. **Guardrails & safety:** Pre-call/post-call **Prompt Injection detection**
   (Prompt Shields), **Azure AI Content Safety**, and **PII redaction** before
   prompts leave the cluster.
3. **MCP Gateway & A2A:** An internal **Model Context Protocol (MCP)** tool server
   governed by LiteLLM, plus **Agent-to-Agent (A2A)** collaboration with unified
   trace/cost correlation.
4. **Policies, Teams & Tag-Based Routing:** Multi-team budgets (`30d` resets),
   per-team model/tool allowlists, and **tag-based data-residency routing**
   (`eu-only` → `swedencentral`, `us-only` → `eastus`).

| Area | Scenario 3 | Scenario 4 |
| --- | --- | --- |
| Callers | 2 static RAG apps | **Planner + Specialist Agents (A2A)** across **2 Teams** |
| Tooling | Direct app-to-Cosmos RAG | **MCP Server behind LiteLLM MCP Gateway** |
| Routing | Complexity + usage-based pool | **+ Tag-based residency routing** (`eu-only`, `us-only`) & fallbacks |
| Safety | NetworkPolicy + RBAC only | **Prompt Injection Shields + Content Safety + PII Redaction** |
| Governance | Per-key RPM & total budget | **Organizations/Teams, 30d rolling budgets, model & tool ACLs** |
| Observability | Pod logs + raw `/metrics` | **OTel Collector + Jaeger + Prometheus + Grafana + Audit Logs** |

## Architecture

![Scenario 4 Architecture: Enterprise AI Gateway, Agents, Guardrails & Observability](architecture.png)

```text
Browser (port-forward)
   |
   v
Triage / Planner Agent (Team A Virtual Key, tag: us-only / eu-only)
   |
   |-- A2A Protocol (shared trace_id & session_id) --> Specialist RAG Agent (Team B Key)
   |                                                          |
   +----------------------------+-----------------------------+
                                |
                                v
               LiteLLM Enterprise Gateway (HPA 2-5 Pods)
                 |-- 1. Guardrails: Prompt Shield + Content Safety + PII Redact
                 |-- 2. Policy: Team Budget + Model/Tool Allowlist + Audit Log
                 |-- 3. Router: Tag-Based Residency + Auto Router + Fallbacks
                 |-- 4. MCP Gateway: Tool Auth + Execution Tracing
                 |
        +--------+--------------------+---------------------+
        |                             |                     |
        v                             v                     v
  OTel Collector               Internal MCP Server    Private Endpoints (snet-pe)
   |-- Jaeger (Traces)          |-- cosmos_rag         |-- AI Content Safety (PE)
   |-- Prometheus + Grafana     |-- cluster_health     |-- Foundry eastus (us-only)
   |-- Audit Logs (PG / Blob)   |-- cost_lookup        |-- Foundry swedencentral (eu-only)
                                                       |-- Cosmos DB (eastus2)
```

## Four Core Pillars

### 1. Observability, LLM Tracing, Agent Metrics & Audit Logs
- **Distributed LLM & Agent Tracing (OpenTelemetry → Jaeger):**
  - LiteLLM emits OTel spans (`callbacks: ["otel"]`) covering gateway auth,
    guardrail latency, router selection, and Foundry inference.
  - Planner/Specialist agents propagate W3C `traceparent` across **A2A** calls and
    **MCP** tool invocations so a multi-step agent run appears as **one end-to-end
    trace** in Jaeger.
- **Prometheus + Grafana Dashboards:**
  - Track **TTFT**, **tokens/sec**, **`cached_tokens`**, **per-team/key spend**,
    **`429` & fallback rates**, **guardrail block counts**, **agent step count**,
    and **MCP tool latency/errors**.
- **Compliance Audit Logs:**
  - Persist structured audit records (timestamp, `team_id`, `key_alias`,
    `trace_id`, `tags`, selected region/model, guardrail verdicts, tool calls,
    token usage, cost) to **PostgreSQL** and/or **Azure Blob Storage** (via
    Private Endpoint), with configurable payload redaction.

### 2. Guardrails, Prompt Injection & Content Safety
- **Pre-Call Prompt Injection & Jailbreak Detection:**
  - Wire **Azure AI Content Safety (Prompt Shields)** over a Private Endpoint
    (`publicNetworkAccess: Disabled`) as a `pre_call` guardrail to reject
    jailbreak attempts and indirect prompt injections inside retrieved RAG chunks.
- **PII Redaction (`pre_call`):**
  - Mask sensitive patterns (emails, phone numbers, tokens, subscription IDs)
    in-cluster before forwarding prompts to Foundry.
- **Post-Call Harm Filtering (`post_call`):**
  - Score generated responses against Content Safety harm categories (Hate,
    Self-Harm, Sexual, Violence) before returning to the user.
- **Policy-Scoped Guardrails:**
  - Attach strict guardrails by default to external/agent keys (`default_on: true`)
    while allowing controlled testing of block vs. pass behavior.

### 3. MCP Gateway & A2A (Agent-to-Agent)
- **Internal MCP Server (`mcp-infra-tools`):**
  - Expose structured tools over MCP inside `ai-lab`:
    - `cosmos_rag_search`: queries Scenario 3's Cosmos DB vector index over
      Private Link.
    - `cluster_health_summary`: reads sanitized Pod/HPA readiness in `ai-lab`.
    - `spend_summary`: queries PostgreSQL spend/budget status per team.
  - Register the server behind **LiteLLM's MCP Gateway** so agents never hold
    direct MCP credentials and every tool call is authorized, rate-limited, and
    logged.
- **A2A Multi-Agent Workflow:**
  - **Planner/Triage Agent** receives a user task, calls **Specialist RAG Agent**
    via A2A (`/.well-known/agent.json` + task endpoint), which invokes MCP tools
    and LiteLLM models, returning a grounded, cited answer under one unified
    `trace_id` and session budget.

### 4. Tag-Based Routing, Teams, Policies & Budgets
- **Multi-Team Governance (`Organization → Team → Virtual Key`):**
  - `team-platform` (`max_budget: $20`, `budget_duration: 30d`) and
    `team-research` (`max_budget: $5`, `budget_duration: 30d`), with key
    expiration and separate allowed model/MCP tool lists.
- **Tag-Based Data-Residency Routing (`enable_tag_filtering: true`):**
  - Requests tagged `us-only` route **only** to `foundry-ais3-95ed75` (`eastus`).
  - Requests tagged `eu-only` route **only** to `my-ai-foundry-rkj` (`swedencentral`).
  - Untagged requests use `usage-based-routing-v2` across both regions.
- **Explicit Fallbacks & Policies:**
  - `context_window_fallbacks`: escalate `fast` → `capable` if a prompt exceeds
    context limits, with `fallbacks` logged as an observable metric/span.

## Acceptance Criteria for Implementation

1. **End-to-End OTel Trace:** One user prompt to the Planner Agent produces a
   single Jaeger trace spanning Planner → A2A → Specialist Agent → LiteLLM →
   Guardrail → MCP Tool → Foundry.
2. **Grafana Dashboards:** Live panels display TTFT, `cached_tokens`, per-team
   spend, guardrail blocks, and MCP tool latency.
3. **Audit Trail:** Every LLM and MCP call writes a structured audit record with
   `team_id`, `trace_id`, `tags`, and guardrail verdict.
4. **Prompt Injection Block:** A jailbreak / prompt-injection test prompt is
   blocked pre-call with an explicit guardrail error before reaching Foundry.
5. **PII Redaction:** A prompt containing synthetic PII (email/phone) is masked
   before reaching Foundry.
6. **Tag-Based Routing:** `tags: ["eu-only"]` hits only `swedencentral`;
   `tags: ["us-only"]` hits only `eastus`.
7. **MCP Governance:** Unauthorized virtual keys are denied access to restricted
   MCP tools; authorized keys execute and log tool calls via LiteLLM.
8. **Team Budget Isolation:** Exhausting `team-research`'s budget blocks its
   keys while `team-platform` continues operating.

## Decisions Before Building

- **Azure AI Content Safety resource:** Provision a new `ContentSafety` S0
  account + Private Endpoint in `rg-ai-scenario-3` (`eastus`), or use an
  in-cluster open-source guardrail container (e.g., Presidio + regex) to avoid
  extra Azure PaaS setup.
- **Audit Log sink:** PostgreSQL table (`LiteLLM_AuditLogs` / custom table) vs.
  adding an Azure Storage Blob container with a Private Endpoint.
- **Node sizing on `aks-ai-scenario-3`:** Running Jaeger + Prometheus + Grafana +
  OTel Collector + MCP Server + 2 Agents alongside Scenario 3 pods may require
  scaling `aks-ai-scenario-3` from 2 to 3 `Standard_D2s_v3` nodes temporarily.
