# Scenario 3 FAQ: Private-Network AI Platform on AKS

30 questions and answers explaining Scenario 3's private networking, keyless authentication, gateway governance, Cosmos DB RAG, context engineering, and prompt caching.

---

## Private Networking & Zero-Public-Data-Plane

### 1. What does "zero public data plane" mean in Scenario 3?
All prompts, completions, embeddings, RAG document chunks, and vector queries travel inside your Azure VNet (`10.20.0.0/16`) over **Azure Private Endpoints** and **Private DNS**, with `publicNetworkAccess: Disabled` on Microsoft AI Foundry and Azure Cosmos DB.

### 2. Why do we need Private DNS Zones when using Private Endpoints?
Private Endpoints assign a private `10.20.x.x` IP to Foundry and Cosmos DB, but applications still connect using the service's HTTPS hostname (so TLS certificates validate). Linking `privatelink.openai.azure.com` and `privatelink.documents.azure.com` to the AKS VNet makes in-cluster DNS resolve those hostnames to the private IPs instead of public IPs.

### 3. Does anything still use the public internet?
Two control/identity paths remain unless isolated further:
- **Microsoft Entra ID (`login.microsoftonline.com`):** Workload Identity exchanges OIDC tokens for Entra ID access tokens. Data payloads (prompts/answers/embeddings) never go through Entra ID.
- **ACR Basic SKU:** Azure Container Registry only supports Private Endpoints on the **Premium** SKU. You can use Basic for lower lab cost or Premium for private image pulls.

### 4. Why can't the App pods call Foundry directly over its Private Endpoint?
Even though Foundry's Private Endpoint is inside the VNet, [k8s/network-policies.yaml](k8s/network-policies.yaml) blocks App pod egress to everything except `litellm:4000`, `kube-dns:53`, and the Cosmos DB Private Endpoint. All LLM and embedding calls must pass through LiteLLM.

---

## Keyless Authentication

### 5. How does LiteLLM authenticate to Foundry without an API key?
LiteLLM's `ServiceAccount` uses **AKS Workload Identity** backed by a User-Assigned Managed Identity with the **`Cognitive Services OpenAI User`** RBAC role on Foundry. LiteLLM requests a short-lived Entra ID token (`https://cognitiveservices.azure.com/.default`) at runtime—zero Foundry keys exist in Key Vault or Kubernetes Secrets.

### 6. How do the App pods authenticate to Cosmos DB without a primary key?
The App `ServiceAccount` uses **AKS Workload Identity** with **`Cosmos DB Built-in Data Contributor`** data-plane RBAC on the Cosmos DB account, using `DefaultAzureCredential` in Python (`azure-identity` + `azure-cosmos`).

---

## Stateful Gateway Governance

### 7. Why did Scenario 3 add PostgreSQL for LiteLLM when Scenario 2 was stateless?
Stateless LiteLLM only supports a static proxy key. Adding **PostgreSQL** unlocks database-backed **virtual keys**, letting LiteLLM enforce independent **RPM**, **TPM**, and **spend budgets** per app and persist token/cost logs.

### 8. Why run PostgreSQL inside AKS instead of Azure Database for PostgreSQL?
An in-cluster PostgreSQL Pod with a small PVC costs ~$0.10–$0.20/day and keeps the lab self-contained. In production, you would swap it for Azure Database for PostgreSQL Flexible Server with a Private Endpoint and automated backups.

### 9. How do we prove App A cannot starve App B?
`deploy.ps1` generates two virtual keys via LiteLLM: **App A** gets a strict low RPM/budget cap, while **App B** gets a higher cap. `test.ps1` sends bursts through App A until LiteLLM returns `429`, then verifies App B still succeeds.

---

## RAG with Cosmos DB Vector Search

### 10. Why use Azure Cosmos DB for NoSQL instead of `pgvector`?
Both work well for RAG. Cosmos DB for NoSQL gives you native **DiskANN vector indexing**, **Serverless** pay-per-request pricing (near $0 when idle), native **Private Endpoints**, and **keyless Entra ID data-plane RBAC**—a common Azure-native pattern.

### 11. How are documents ingested and searched?
1. The app splits sample markdown/runbook text into overlapping chunks.
2. It calls LiteLLM's `/v1/embeddings` endpoint (`text-embedding-3-small` on Foundry).
3. It stores `{id, source, text, embedding}` in Cosmos DB (`ragdb` / `chunks`).
4. On `/ask`, the app embeds the user's question and runs a Cosmos DB `VectorDistance(...)` query over Private Link to fetch the top-k chunks.

---

## Context Engineering, Prompt Caching & Streaming

### 12. What is Context Engineering in this lab?
Instead of dumping raw text into a prompt, `app/server.py` explicitly allocates token budgets across:
- **Static prefix:** system instructions, citation rules, and shared architecture reference
- **Retrieved RAG context:** top-k Cosmos DB chunks filtered by similarity
- **Conversation history:** compacted recent turns
- **User query + output headroom**

### 13. How does Prompt Caching work with Azure OpenAI, and why does prompt ordering matter?
Azure OpenAI automatically caches static prompt prefixes of **≥ 1,024 tokens** (in 128-token increments), lowering prefill latency (TTFT) and input token cost (`prompt_tokens_details.cached_tokens`). Because caching matches from the **start** of the prompt, static instructions and reference material must go **first**, and dynamic RAG chunks/user questions must go **last**.

### 14. What is the difference between Provider Prompt Caching and Gateway Response Caching?
- **Provider prompt caching (`cached_tokens`):** Foundry still runs inference, but skips recomputing attention for the shared prefix.
- **Gateway response caching:** LiteLLM/Redis returns a previously stored answer without calling Foundry at all.

### 15. Why stream responses with SSE instead of waiting for the full JSON response?
Server-Sent Events (`stream: true`) send tokens to the browser as soon as they are generated, making **Time-to-First-Token (TTFT)** immediately visible and preventing browser/gateway timeouts on longer `gpt-4o` answers.

### 16. How do we prevent RAG hallucinations?
The system prompt instructs the model to answer **only** from the supplied Cosmos DB chunks, cite `[source]` identifiers, and explicitly state when the retrieved context does not contain the answer.

---

## Operations, Cost & Cleanup

### 17. Why keep AKS in a single region while deploying AI Foundry in two regions?
Running a second AKS cluster doubles fixed VM costs, whereas a second Foundry (`AIServices`) account with `GlobalStandard` deployments costs **$0 when idle** (you only pay per token). Cross-region Private Endpoints in your `eastus` VNet connect privately to both `eastus` and `swedencentral` Foundry deployments, giving you independent regional TPM quotas and `429` failover via LiteLLM's `usage-based-routing-v2` + Redis.

### 18. What does Scenario 3 cost to run?
Roughly **~$5.70–$6.90/day** if left running 24 hours with 2 × `Standard_D2s_v3` AKS nodes + Private Endpoints + ACR Basic (or **~$1–$2** if you run it for a few hours and stop/delete it). Foundry tokens and Cosmos DB Serverless cost **$0** when idle.

### 19. How do I test Scenario 3 in my browser?
Use `kubectl port-forward` to `service/rag-app-a` (port `8086`) or `service/rag-app-b` (port `8087`) bound to `127.0.0.1` so no public LoadBalancer IP is exposed.

### 20. How do I clean up all Scenario 3 resources?
Delete the Scenario 3 resource group:
```powershell
az group delete --name rg-ai-scenario-3 --yes --no-wait
```
Because Scenario 3 uses its own VNet, Private Endpoints, Cosmos DB, and AKS cluster in `rg-ai-scenario-3`, deleting that group cleans up all Scenario 3 resources without touching Scenarios 1 or 2. Note: if you reused an external secondary Foundry (such as `my-ai-foundry-rkj`), re-enable `publicNetworkAccess` on it if you need public access again.

---

## Deep Dive: Virtual Keys, Redis, OIDC & Troubleshooting

### 21. What are Virtual Keys, and how are they different from `LITELLM_MASTER_KEY` and Foundry keys?
- **Virtual Keys (`app-a-gateway-secret`, `app-b-gateway-secret`):** Gateway-issued tokens stored in PostgreSQL (`LiteLLM_VerificationToken`). Each app sends its own virtual key to LiteLLM, which enforces per-app `rpm_limit`, `max_budget`, and allowed models (`["auto", "embed"]`).
- **`LITELLM_MASTER_KEY`:** Admin-only key kept in `litellm-db-secret` for calling `/key/generate` and signing in to the LiteLLM Admin UI (`/ui`). Apps never receive it.
- **Foundry keys:** Not used at all—LiteLLM authenticates to Foundry using Workload Identity (`id-litellm-s3`).

### 22. What does Redis actually do in Scenario 3?
Because LiteLLM scales across **2–5 HPA pods**, each pod needs a shared, fast in-memory store:
1. **Shared router state (`usage-based-routing-v2`):** Tracks per-minute TPM/RPM usage per Foundry deployment (`eastus` vs. `swedencentral`) across all LiteLLM pods.
2. **Shared `429` cooldowns (`cooldown_time: 30`):** If one LiteLLM pod hits a rate limit on `eastus`, all pods immediately shift traffic to `swedencentral` for 30 seconds.
3. **Gateway response cache (`ttl: 300`):** Caches identical prompt responses for 5 minutes so repeated questions return in milliseconds without calling Foundry.

### 23. How does `usage-based-routing-v2` track Foundry TPM in Redis?
For each deployment in `model_list` (with `tpm: 50000`), LiteLLM maintains minute-bucketed `tpm` and `rpm` keys in Redis. Before forwarding a request (`enable_pre_call_checks: true`), it selects the healthy deployment with the lowest current usage/most headroom, then increments the counter by `usage.total_tokens` once the response returns.

### 24. How does LiteLLM's OIDC Workload Identity config work without `DefaultAzureCredential`?
In [k8s/litellm-config.yaml](k8s/litellm-config.yaml), each Azure model sets:
```yaml
azure_ad_token: "oidc/file//var/run/secrets/azure/tokens/azure-identity-token"
```
AKS Workload Identity projects the pod's federated OIDC token to that file path along with `AZURE_CLIENT_ID` and `AZURE_TENANT_ID`. LiteLLM exchanges that OIDC assertion with Microsoft Entra ID for a `https://cognitiveservices.azure.com/.default` bearer token and caches it until expiry.

### 25. Why doesn't `id-rag-app-s3`'s Cosmos DB role show up in Azure Portal's "Access control (IAM)" blade?
Cosmos DB uses **SQL data-plane RBAC** (`az cosmosdb sql role assignment`), which is separate from Azure Resource Manager (ARM) IAM. The role `Cosmos DB Built-in Data Contributor` is assigned directly on `cosmos-ais3-95ed75` at the data plane and can be listed with `az cosmosdb sql role assignment list`.

### 26. Why is Cosmos DB in `eastus2` while AKS and the Private Endpoint are in `eastus`?
If `eastus` has a temporary Cosmos DB Serverless capacity restriction, `deploy.ps1` places the Cosmos account in `eastus2` (`-CosmosLocation eastus2`) while keeping `pe-cosmos-s3` inside `vnet-ai-scenario-3` in `eastus`. Azure Private Link routes traffic privately across regions over the Azure backbone.

### 27. How do I open the LiteLLM Admin UI (`/ui`) to inspect keys, spend, and routing?
Retrieve `LITELLM_MASTER_KEY` from `litellm-db-secret`, port-forward `service/litellm 4000:4000`, and open `http://127.0.0.1:4000/ui` (username: `admin`). Because `litellm` runs in stateful PostgreSQL mode, the UI shows live virtual keys, budgets, spend logs, and which Foundry region served each call.

### 28. How does `usage-based-routing-v2` affect Azure OpenAI prompt caching (`cached_tokens`)?
Prompt caches (`cached_tokens`) live **per Foundry deployment**. If `usage-based-routing-v2` alternates traffic between `eastus` and `swedencentral`, a prefix cached in `eastus` won't be warm in `swedencentral` until that region also sees the prefix once—after which both regions cache it independently.

### 29. How can I prove that answers are really coming from Cosmos DB RAG and not model memory?
Ingest a unique, fictional fact via `POST /ingest` (for example, an internal escalation code), then query `POST /ask` twice: once with `"use_rag": true` (returns the fact with `[source]` citations) and once with `"use_rag": false` (skips Cosmos DB and refuses/states the fact is unknown).

### 30. What happens when `litellm-hpa` scales LiteLLM from 2 to 5 pods?
Each LiteLLM pod opens a small PostgreSQL connection pool (up to ~10 connections) and shares rate-limit/cooldown/cache state in Redis. Keep `maxReplicas` (`5`) well within PostgreSQL's `max_connections` (`100` by default on `postgres:16-alpine`), and remember that `ClusterIP` load-balances connections across pods.
