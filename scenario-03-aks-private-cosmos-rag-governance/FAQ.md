# Scenario 3 FAQ: Private-Network AI Platform on AKS

20 questions and answers explaining Scenario 3's private networking, keyless authentication, gateway governance, Cosmos DB RAG, context engineering, and prompt caching.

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
Because Scenario 3 uses its own VNet, Private Endpoints, Cosmos DB, and AKS cluster in `rg-ai-scenario-3`, deleting that group cleans up all Scenario 3 resources without touching Scenarios 1 or 2.
