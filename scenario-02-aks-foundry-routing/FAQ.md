# Scenario 2 FAQ: One App, Gateway-Owned Routing on AKS

20 questions and answers to help you understand how Scenario 2 works, why each piece exists, and how it differs from Scenario 1.

---

## Architecture & Goals

### 1. What is Scenario 2, and how does it differ from Scenario 1?
Scenario 1 ran **two** apps locally on `kind`, using **Portkey** with app-supplied routing policy and **self-hosted vLLM** models on CPU. Scenario 2 runs **one** app on **AKS**, using **LiteLLM** as a gateway-owned router in front of **managed Microsoft AI Foundry** endpoints (`gpt-5.4-nano` and `gpt-4o`).

### 2. Why is there only one user-facing app here?
In Scenario 1, each app knew its fixed purpose (`explain` vs. `summarize`) and sent that intent to the gateway. Here, a single general app (`ai-assistant`) sends only the user's prompt and a fixed `model: "auto"` alias, letting the gateway decide which backend model should answer.

### 3. Where do the LLMs actually run—in AKS or in Azure?
The LLMs run in **Microsoft AI Foundry** as managed endpoints, not inside AKS. AKS only hosts the lightweight Python web app (`ai-assistant`) and the **LiteLLM** gateway. That is why Scenario 2 does not need GPU nodes or large model-cache PVCs.

### 4. Why run LiteLLM inside AKS instead of calling Foundry directly from the app?
Putting LiteLLM in front of Foundry centralizes:
- **Routing policy:** changing which model handles simple vs. complex prompts only requires updating `litellm-config` and rolling out LiteLLM—zero app code or app config changes.
- **Credentials:** only LiteLLM holds the Foundry API key; the user-facing app never sees it.
- **Observability & controls:** a single place for timeouts, retry policy, request IDs, and model-selection evidence.

---

## Routing & Models

### 5. How does LiteLLM decide whether to send a prompt to `gpt-5.4-nano` or `gpt-4o`?
LiteLLM is configured with `auto_router/complexity_router` and `classifier_type: llm` in [k8s/litellm-config.yaml](k8s/litellm-config.yaml). On each request to `model: auto`, LiteLLM first asks the `fast` model (`gpt-5.4-nano`) to classify the prompt into `SIMPLE`, `MEDIUM`, `COMPLEX`, or `REASONING`:
- `SIMPLE` / `MEDIUM` → routed to `fast` (`gpt-5.4-nano`)
- `COMPLEX` / `REASONING` → routed to `capable` (`gpt-4o`)

### 6. What is the `auto` model alias, and can a user override it?
`auto` is a logical model name defined inside LiteLLM's `model_list`. The app backend ([app/server.py](app/server.py)) ignores any extra fields from the browser (like a user-supplied `"model": "gpt-4o"` in the JSON body) and always sends `model: "auto"`.

### 7. Why does `gpt-5.4-nano` handle both classification and `SIMPLE`/`MEDIUM` answers?
Using `gpt-5.4-nano` as both the classifier and the `fast` answer model means we only need **two** Foundry deployments instead of three, keeping setup simpler and classification fast and inexpensive. The trade-off is that classification and `SIMPLE`/`MEDIUM` answers share `gpt-5.4-nano`'s TPM quota.

### 8. How do we know which model actually answered if the app only asked for `auto`?
By default, LiteLLM's `auto_router` stamps `model: "auto"` on the response body. We set `return_raw_model_name: true` in [k8s/litellm-config.yaml](k8s/litellm-config.yaml) so LiteLLM returns the actual backend model version (for example, `gpt-5.4-nano-2026-03-17` or `gpt-4o-2024-11-20`), which the UI and `test.ps1` display and assert on.

### 9. What happens if the classifier fails or if a Foundry endpoint fails?
- **Classifier failure:** `classifier_fallback: heuristic` lets LiteLLM fall back to its built-in fast heuristic scorer so a classifier timeout does not block the request.
- **Answer endpoint failure:** `num_retries: 0` disables retries and no cross-model fallback is configured, so upstream failures return an explicit `502`/`503`/`504` error with a `request_id` rather than silently substituting another model.

---

## Microsoft AI Foundry & Endpoints

### 10. Why use a standalone `AIServices` Foundry resource instead of an Azure AI Hub?
Standalone `AIServices` resources are the modern Foundry pattern: you get direct model deployments, keys, and OpenAI-compatible endpoints without provisioning legacy Hub/ML workspace infrastructure.

### 11. Why are there multiple Foundry URLs, and which one does LiteLLM use?
A single `AIServices` Foundry resource exposes several hostnames:
- `https://<name>.openai.azure.com/` — **OpenAI Language Model Instance API** (used by LiteLLM's `azure/` provider for `gpt-5.4-nano` and `gpt-4o`).
- `https://<name>.services.ai.azure.com/` — **AI Foundry / Model Inference API** (used by `azure_ai/` or the Inference SDK).
- `https://<name>.services.ai.azure.com/api/projects/<project>` — **Foundry Project endpoint** (used by the AI Projects SDK / Agents, **not** by LiteLLM).

### 12. Why is `drop_params: true` configured in LiteLLM?
Newer OpenAI model families (such as `gpt-5.4-nano`) can reject parameters like `temperature` or `max_tokens` if they differ from what the model supports. Setting `drop_params: true` tells LiteLLM to strip unsupported parameters rather than failing the request.

---

## Security, Identity & Secrets

### 13. How does LiteLLM get the Foundry API key without storing secrets in Git or YAML?
1. [deploy.ps1](deploy.ps1) stores the Foundry API key in **Azure Key Vault**.
2. AKS **Workload Identity** (OIDC federation) links the `litellm` Kubernetes `ServiceAccount` to a User-Assigned Managed Identity that has `Key Vault Secrets User` RBAC.
3. The **Secrets Store CSI Driver** mounts the Key Vault secrets into the `litellm` pod and syncs them to a Kubernetes `Secret` (`litellm-secrets`) injected as `FOUNDRY_API_KEY` and `LITELLM_MASTER_KEY`.

### 14. What is `LITELLM_MASTER_KEY` and why does `ai-assistant` have `GATEWAY_API_KEY`?
`LITELLM_MASTER_KEY` secures the LiteLLM proxy so unauthenticated callers cannot invoke `/v1/chat/completions`. `ai-assistant` receives a copy in `app-gateway-secret` (`GATEWAY_API_KEY`) to authenticate to LiteLLM—while still **never** receiving `FOUNDRY_API_KEY`.

### 15. How do we prevent `ai-assistant` from bypassing LiteLLM and calling Foundry directly?
Two layers work together:
1. **No credentials:** `ai-assistant` does not have `FOUNDRY_API_KEY` and its `ServiceAccount` has no Key Vault access.
2. **NetworkPolicy:** [k8s/network-policies.yaml](k8s/network-policies.yaml) restricts `ai-assistant` egress to **only** `litellm` (port `4000`) and `kube-dns` (port `53`). Direct HTTPS egress from the app pod to Foundry is blocked by Azure Network Policy.

### 16. Why run LiteLLM in stateless mode instead of with PostgreSQL, and what is the trade-off?
Stateless config-only mode avoids provisioning and paying for a PostgreSQL database in a learning lab. The trade-off is that LiteLLM cannot issue database-backed **virtual keys** (separate per-app keys restricted to `model: auto` with persisted spend tracking); instead, `ai-assistant` uses the gateway key and we verify routing/usage via responses and pod logs.

---

## Deployment, Operations & Cost

### 17. How does `deploy.ps1` work in a fresh Azure subscription with no local Docker?
[deploy.ps1](deploy.ps1) generates unique per-subscription resource names if none are provided, creates Foundry + `gpt-5.4-nano` + `gpt-4o`, creates Key Vault + RBAC, builds and pushes the app container image in Azure using `az acr build` (no local Docker Desktop needed), creates AKS with Workload Identity + CSI + Azure Network Policy, and deploys all Kubernetes manifests.

### 18. What costs money in Scenario 2 even when nobody is sending prompts?
- **AKS nodes** (`2 × Standard_D2s_v3`) and **ACR** (`Basic`) incur ongoing hourly/daily infrastructure charges while running.
- **Foundry (`GlobalStandard`)** charges per token only when requests are made (note that most requests make **two** model calls: classification + generation).

### 19. Why can't `ai-assistant` or `litellm` be reached from the public internet by default?
Both Services use `type: ClusterIP` with no public LoadBalancer or Ingress. For lab testing, you connect over an authenticated `kubectl port-forward` bound to `127.0.0.1`. Exposing the app publicly requires adding TLS, Ingress, and user authentication.

### 20. How do I clean up Scenario 2 safely without deleting my existing Foundry or Key Vault?
If you deployed everything into the default `rg-ai-scenario-2` resource group, deleting that resource group removes AKS, ACR, Managed Identity, and any newly created Foundry/Key Vault inside it:
```powershell
az group delete --name rg-ai-scenario-2 --yes --no-wait
```
If you passed `-FoundryResourceGroup` / `-KeyVaultResourceGroup` pointing to separate existing resource groups, those external resources remain untouched.
