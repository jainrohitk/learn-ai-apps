# Scenario 3: Private-Network AI Platform on AKS (Governance, Keyless Auth, RAG & Streaming)

![Hosting: AKS + Private Link](https://img.shields.io/badge/Hosting-AKS_Private_Link-326CE5)
![Models: Multi--Region Foundry](https://img.shields.io/badge/Models-Multi--Region_Foundry-0078D4)
![RAG: Cosmos DB Vector](https://img.shields.io/badge/RAG-Cosmos_DB_Vector-00897B)
![Gateway: LiteLLM + PG + Redis](https://img.shields.io/badge/Gateway-LiteLLM_%2B_PG_%2B_Redis-635BFF)
![Auth: Keyless Entra ID](https://img.shields.io/badge/Auth-Keyless_Entra_ID-1a7f37)

## Goal

Build a production-style AI platform on Azure Kubernetes Service (AKS) where
**model inference, embeddings, vector search, and secrets stay off the public
internet** using **Azure Private Endpoints**, **keyless Entra ID authentication**,
**per-app gateway governance**, **Cosmos DB RAG**, and **token streaming (SSE)**.

| Area | Scenario 2 | Scenario 3 |
| --- | --- | --- |
| Apps | 1 app (`ai-assistant`) | 2 apps (`rag-app-a`, `rag-app-b`) with independent virtual keys & quotas |
| Gateway mode | Stateless LiteLLM (1 pod) | **Stateful LiteLLM (HPA 2–5 pods) + PostgreSQL + Redis** |
| Foundry scaling | 1 Foundry endpoint (`eastus`) | **Multi-region Foundry pool** (`eastus` + `swedencentral`) with `usage-based-routing-v2` & `429` failover |
| Foundry auth | API key in Key Vault | **Keyless Entra ID** (AKS Workload Identity) |
| Grounding / RAG | None | **Azure Cosmos DB for NoSQL (Vector Search)** + Foundry embeddings |
| Response UX | Blocking single-turn | **Streaming (SSE)** + context engineering + prompt caching |
| Network path | Public Foundry endpoint + Key Vault | **Private Endpoints + Private DNS + `publicNetworkAccess: Disabled`** |

## Architecture

![Scenario 3 Architecture: Private-Network AI Platform on AKS](architecture.png)

```text
User (authenticated port-forward / VPN)
   |
   v
Single-Region AKS Cluster (eastus, VNet: 10.20.0.0/16, Azure CNI + NetworkPolicy)
   |
   |-- App A (Virtual Key A) --+
   |                           |--> LiteLLM Gateway (HPA 2-5 pods, ClusterIP)
   |-- App B (Virtual Key B) --+        |-- PostgreSQL (PVC: virtual keys, budgets, spend)
   |                                    |-- Redis (ClusterIP: shared limits, 429 cooldowns, cache)
   | (App A/B RAG retrieval)            |
   v                                    | (Keyless Entra ID + usage-based-routing-v2)
Private Endpoint: Cosmos DB (snet-pe)   +---> Private Endpoint: Foundry Primary (eastus)
   |-- privatelink.documents.azure.com  |
   |-- Vector Search (DiskANN)          +---> Private Endpoint: Foundry Secondary (swedencentral)
```

## Private Networking & DNS Design

All data-plane traffic between AKS and Azure PaaS services traverses **Azure
Private Link** inside a single VNet (`10.20.0.0/16`):

| Service | Private Endpoint Subnet | Private DNS Zone | Public Access |
| --- | --- | --- | --- |
| **Microsoft AI Foundry** | `snet-pe` | `privatelink.openai.azure.com`, `privatelink.cognitiveservices.azure.com` | `Disabled` |
| **Azure Cosmos DB (NoSQL)** | `snet-pe` | `privatelink.documents.azure.com` | `Disabled` |
| **Azure Key Vault** (if used for DB/master secret) | `snet-pe` | `privatelink.vaultcore.azure.net` | `Disabled` |
| **Azure Container Registry** | `snet-pe` *(requires Premium SKU)* | `privatelink.azurecr.io` | `Disabled` *(if Premium)* |

**Important notes:**
- **Dedicated Foundry or shared VNet:** Disabling `publicNetworkAccess` on `azure-ai-foundry-rkj` would block Scenario 2's cluster unless both share the VNet or Scenario 3 provisions its own Foundry resource.
- **ACR Private Endpoint cost:** Private Endpoints for ACR require the **Premium** SKU. If keeping costs minimal in a lab, either use ACR Premium temporarily or note that image pulls are the one exception if Basic SKU is kept.
- **Entra ID token exchange:** Workload Identity still exchanges OIDC tokens with Microsoft Entra ID (`login.microsoftonline.com`), while **all prompts, completions, embeddings, and RAG documents** stay on private IPs.
- **In-cluster isolation:** `NetworkPolicy` restricts App A/B egress to `litellm:4000`, `kube-dns:53`, and the Cosmos DB Private Endpoint CIDR—blocking direct App → Foundry traffic even over private IPs.

## Key Capabilities

### 1. Stateful Gateway Governance & Scale-Out (LiteLLM + PostgreSQL + Redis + HPA)
- **PostgreSQL in AKS** backs LiteLLM's virtual-key store, budgets, and spend logs.
- **Redis in AKS** shares RPM/TPM rate-limit counters, `429` deployment cooldowns, and optional exact-match response caching across **2–5 HPA-scaled `litellm` pods**.
- **Multi-region Foundry pooling (single-region AKS):** LiteLLM pools **primary (`eastus`)** and **secondary (`swedencentral`)** Foundry deployments under `fast`, `capable`, and `embed` using `usage-based-routing-v2`, `num_retries: 2`, and 30s cooldowns—giving independent regional TPM quotas with **$0 idle compute** for the secondary Foundry.
- Each calling app gets its own **virtual key** restricted to allowed model aliases, with independent **RPM**, **TPM**, and **spend budgets**. Exhausting App A's quota returns `429` to App A without affecting App B.

### 2. Keyless Entra ID Authentication
- **LiteLLM → Foundry:** `litellm` `ServiceAccount` uses AKS Workload Identity with **`Cognitive Services OpenAI User`** RBAC—no Foundry API keys are created or stored.
- **App → Cosmos DB:** App `ServiceAccount` uses AKS Workload Identity with **`Cosmos DB Built-in Data Contributor`** RBAC—no Cosmos primary/secondary keys.

### 3. RAG with Cosmos DB Vector Search
- Deploy **`text-embedding-3-small`** on Foundry alongside `gpt-5.4-nano` (`fast`) and `gpt-4o` (`capable`).
- Ingest sample markdown/runbook chunks through LiteLLM's `/v1/embeddings` endpoint and store text + vectors in **Cosmos DB for NoSQL (Serverless)** with a DiskANN vector index.
- At query time, the app embeds the user's question via LiteLLM, retrieves top-k chunks from Cosmos DB over Private Link, and sends the grounded prompt to LiteLLM with **streaming (`stream: true`)**.

### 4. Context Engineering, Prompt Caching & Structured Outputs
- **Prefix-ordered context assembly (for Prompt Caching):** Place static system
  instructions, output schemas, and shared domain reference material at the
  **start** of the prompt (≥ 1,024 tokens) and dynamic RAG chunks, conversation
  history, and the user's question at the **end**. This maximizes Azure OpenAI
  **provider prompt caching** (`prompt_tokens_details.cached_tokens`), reducing
  prefill latency (TTFT) and input token cost.
- **Explicit token budgeting:** Allocate bounded token budgets across
  `static prefix` + `top-k RAG chunks` (filtered by similarity threshold) +
  `compacted conversation history` + `user prompt` + `output headroom`.
- **Grounding & citation discipline:** Instruct the model to answer only from
  retrieved Cosmos DB chunks, cite `[source]` IDs, and refuse rather than
  hallucinate when context is insufficient.
- **Provider caching vs. gateway response caching:** Distinguish Azure OpenAI
  prefix caching (`cached_tokens`, still runs generation) from optional LiteLLM
  response caching (returns cached answers without calling Foundry).
- **Structured outputs:** Use JSON schema / `response_format` on non-streaming
  or tool-style endpoints where deterministic `answer` + `citations` fields are needed.

### 5. Streaming (SSE) & Observability
- App backend proxies Server-Sent Events (SSE) from LiteLLM to the browser so Time-to-First-Token (**TTFT**) is visible immediately.
- Expose LiteLLM Prometheus metrics (per-key spend, token counts, `cached_tokens`, TTFT, upstream `429`/error rates) without logging prompt or document bodies.

### 6. LiteLLM Admin UI (`/ui`)
Because Scenario 3 runs LiteLLM in **stateful mode with PostgreSQL**, the built-in
Admin UI is enabled at `/ui` on the gateway service (`ClusterIP` only, never
exposed publicly). You can use it to inspect and manage:
- **Virtual Keys:** view `rag-app-a` and `rag-app-b` keys, `rpm_limit`, `max_budget`, allowed models (`auto`, `embed`), and live spend.
- **Usage & Spend Logs:** per-request token counts, cost, status, and which Foundry deployment (`eastus` vs. `swedencentral`) served each call.
- **Models & Auto Router:** view the pooled `fast`, `capable`, and `embed` deployments and test routing.

To open it locally via loopback port-forward:
```powershell
# Print the admin password (LITELLM_MASTER_KEY)
$b64 = kubectl --context aks-ai-scenario-3 -n ai-lab get secret litellm-db-secret -o jsonpath='{.data.litellm-master-key}'
[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))

# Port-forward LiteLLM and open http://127.0.0.1:4000/ui (username: admin)
kubectl --context aks-ai-scenario-3 -n ai-lab port-forward --address 127.0.0.1 service/litellm 4000:4000
```

## Acceptance Criteria for Implementation

1. `nslookup` from an AKS pod resolves Foundry and Cosmos DB hostnames to `10.20.x.x` private IPs.
2. Direct connections to Foundry or Cosmos DB from outside the VNet fail (`publicNetworkAccess: Disabled`).
3. Zero Foundry API keys and zero Cosmos DB keys exist in Key Vault, Kubernetes Secrets, or app config.
4. App A exhausting its virtual-key RPM/TPM/budget returns `429` while App B continues succeeding.
5. RAG queries retrieve grounded chunks from Cosmos DB and stream answers token-by-token (SSE) with source citations.
6. Repeated queries with a shared static prefix (≥ 1,024 tokens) show non-zero `cached_tokens` in Foundry usage metrics, while dynamic RAG chunks and history stay within their token budget.
7. `NetworkPolicy` blocks App pods from reaching Foundry's private IP directly (must go through LiteLLM).
8. Clean teardown removes the Scenario 3 resource group and verifies no lingering Private Endpoints or billable nodes remain.

## Decisions Before Provisioning

- Reuse/recreate AKS inside a custom VNet (`10.20.0.0/16`) vs. dedicated `rg-ai-scenario-3`.
- Dedicated Scenario 3 Foundry resource vs. disabling public access on `azure-ai-foundry-rkj`.
- ACR **Premium** (full private image pull) vs. **Basic** (keep lab cost low).
- In-cluster PostgreSQL PVC (zero extra PaaS cost) vs. Azure Database for PostgreSQL Flexible Server (Private Endpoint).
- Cosmos DB **Serverless** vs. Free Tier (if available on the subscription).
