# Scenario 2: One App, Gateway-Owned Routing on AKS

![Hosting: AKS](https://img.shields.io/badge/Hosting-AKS-326CE5)
![Models: AI Foundry](https://img.shields.io/badge/Models-AI_Foundry-0078D4)
![Gateway: LiteLLM](https://img.shields.io/badge/Gateway-LiteLLM-635BFF)
![Auth: Key Vault + Workload Identity](https://img.shields.io/badge/Auth-Workload_Identity-1a7f37)
![Scope: implemented lab](https://img.shields.io/badge/Scope-implemented_lab-orange)

## Goal

Run one user-facing AI app and a self-hosted LiteLLM gateway on Azure Kubernetes
Service (AKS). The gateway classifies each prompt and selects a managed Microsoft
AI Foundry model deployment. The app supplies neither routing policy nor intent.

| Area | Scenario 1 | Scenario 2 |
| --- | --- | --- |
| User experience | Two task-specific apps | One prompt interface |
| Hosting | Local kind cluster | AKS for app and gateway |
| Inference | Local vLLM with downloaded weights | Managed Foundry endpoints and API keys |
| Gateway | Portkey | LiteLLM |
| Routing decision | Fixed app intent | Automatic prompt classification inside the gateway |
| Policy location | ConfigMap mounted into apps, sent per request | ConfigMap mounted only into the gateway |

LiteLLM is selected for its documented automatic-routing support. Deploying both
gateways, Azure Container Apps, self-hosted models, and GPU nodes are out of scope.

## Architecture

![Scenario 2 Architecture: Gateway-Owned Routing on AKS](architecture.png)

```text
Browser
   |
   | HTTPS (or loopback port-forward for initial lab access)
   v
One app: UI + backend                         AKS
   |
   | Prompt + fixed "auto" alias + app authentication
   v
LiteLLM gateway                              AKS
   |-- Mounted routing policy (ConfigMap)
   |-- Foundry credentials (Key Vault-backed secret mount)
   |
   | 1. Classify prompt using a small Foundry model
   | 2. Map complexity tier to a configured target
   | 3. Forward the original request to that target
   |
   +----> Foundry: fast deployment
   |
   +----> Foundry: capable deployment
```

AKS hosts the app and routing layer, **not the models**. Foundry performs both
classification and answer generation. The classifier reuses the fast deployment,
so the initial design needs two Foundry deployments, not three.

## Routing contract

The initial policy routes by **prompt complexity**, not by which app was called:

| Gateway classification | Target | Example task |
| --- | --- | --- |
| `SIMPLE` / `MEDIUM` | `fast` | Definitions, short summaries, straightforward explanations |
| `COMPLEX` / `REASONING` | `capable` | Multi-step troubleshooting, architecture trade-offs |

The gateway owns the classification rubric, tier mapping, endpoint URLs,
deployment names, generation limits, and error policy. Classification is a
best-effort model judgment, not a guarantee of difficulty or answer quality.

### Request flow

1. Browser sends `POST /ask` with `{"prompt": "..."}` to the app backend.
2. The backend validates size/type, creates a request ID, and builds a new request
   to LiteLLM's `/v1/chat/completions` using the fixed logical model alias `auto`.
3. LiteLLM classifies the prompt with its configured Foundry classifier deployment.
   The classifier calls a concrete deployment alias, never `auto`, to avoid recursion.
4. Gateway policy maps the result to `fast` or `capable` and calls that endpoint.
5. The backend returns the answer, request ID, and selected-target details from
   gateway evidence. Do not present the `auto` alias as proof of the selected model.

The fixed `auto` alias is an API entry point, **not a client-selected route**.
The backend must not forward arbitrary browser fields or headers. In particular,
it must not accept client-supplied model names, intent, provider configuration,
endpoint URLs, or routing-policy overrides.

### Gateway implementation choice

Use LiteLLM's documented Auto Routing with an LLM classifier and a gateway-owned
tier-to-model mapping. Its current documentation labels this feature **beta**.
The implementation must pin a tested image digest and confirm:

- The selected release supports LLM classification against the chosen Azure API,
  with `drop_params: true` enabled so `gpt-5.4-nano` does not reject standard
  parameters such as `temperature` or `max_tokens`.
- The routing config is loaded from the mounted gateway file at startup.
- **State vs. stateless mode:** LiteLLM virtual keys (per-key `models` allowlists
  restricting the app to `auto` and persisted spend logs) require a PostgreSQL
  database (`DATABASE_URL`). Decide whether to provision a small PostgreSQL
  instance for full virtual-key enforcement or run stateless with a static proxy
  key and verify routing/usage via headers and logs.
- **Selected-model evidence:** By default, `auto_router` restamps the response
  `model` field back to `auto`. Configure `return_raw_model_name: true` (or
  inspect gateway response headers/traces) so the app and tests see the actual
  selected deployment.
- **Classifier prompt isolation:** Keep any app system prompt separate or minimal
  so it does not skew complexity scoring, and note that user prompts could try
  to steer the LLM classifier toward `capable` or `fast`.
- Classifier errors have an explicit, observable policy. Proposed behavior:
  use the gateway's heuristic classifier on classifier failure and record the
  reason; do not silently select a default answer model.

Heuristic classification recovery is distinct from generation fallback. If the
selected answer endpoint fails, return an error; cross-model generation fallback
is disabled for this lab. Do not assume release defaults satisfy these rules.
If the pinned release cannot enforce a requirement, resolve that gap before
publishing deployable manifests.

## Foundry endpoints and secrets

Use the existing standalone **`azure-ai-foundry-rkj`** resource (`eastus`) rather
than an older hub-based workspace. For LiteLLM's `azure/` provider, use its OpenAI
instance endpoint **`https://azure-ai-foundry-rkj.openai.azure.com/`** (not the
Foundry Project URL `.../api/projects/firstProject`). Two `GlobalStandard` Azure
OpenAI chat deployments are already provisioned:

| Target role | Deployment | Model | Version | Capacity |
| --- | --- | --- | --- | --- |
| `fast` (classifier + `SIMPLE`/`MEDIUM`) | `gpt-5.4-nano` | `gpt-5.4-nano` | `2026-03-17` | 2,500K TPM |
| `capable` (`COMPLEX`/`REASONING`) | `gpt-4o` | `gpt-4o` | `2024-11-20` | 50K TPM |

Because `gpt-5.4-nano` handles both prompt classification and `SIMPLE`/`MEDIUM`
answers, both steps share its 2,500K TPM quota. `gpt-4o` has 50K TPM, which is
more likely to hit `429` rate limits under concurrent `COMPLEX`/`REASONING`
testing. Decide whether transient `429` responses should fail fast (like `5xx`)
or use a small bounded retry.

| Setting | Owner / storage |
| --- | --- |
| Classifier rubric, tiers, aliases, endpoint URLs, deployment names, API version | Gateway ConfigMap; no secrets |
| Foundry API keys and gateway authentication secret | Azure Key Vault |
| Access to Key Vault | AKS Workload Identity with least privilege |
| Gateway URL, fixed `auto` alias | App configuration |
| App-to-gateway credential | App-only secret; never exposed to the browser |

Use the Secrets Store CSI driver to mount gateway secrets. AKS must have **OIDC
issuer** and **Workload Identity** enabled, the **Azure Key Vault Provider for
Secrets Store CSI Driver** add-on installed, and a **Federated Identity
Credential** + Key Vault RBAC role (for example, `Key Vault Secrets User`)
binding the LiteLLM `ServiceAccount` to the Managed Identity. The gateway
startup must explicitly load mounted secret files into its environment/config;
mounting them alone is insufficient. Neither the app nor its identity gets
Foundry keys or Key Vault permissions for those keys.

The routing ConfigMap is mounted **only into LiteLLM**. Apply policy changes through
a controlled gateway rollout; do not assume hot reload. Test key rotation and
document whether it requires a restart.

## AKS deployment boundaries

- Use a dedicated namespace and separate app/gateway service accounts.
- Keep LiteLLM on an internal `ClusterIP` Service. Start with a loopback app
  port-forward; require TLS and user authentication before exposing an ingress.
- Restrict app-to-gateway traffic with NetworkPolicy and gateway authentication.
  Deny direct app egress to Foundry; allow it only through the gateway using the
  chosen AKS network/egress controls. A `ClusterIP` alone does not enforce this.
- Use HTTPS for Foundry calls. Decide private endpoints versus restricted public
  endpoints before provisioning; configure DNS and egress accordingly.
- Add resource requests/limits and readiness probes for both workloads.
  Process readiness does not prove end-to-end inference works.
- Keep administrative credentials out of the app. Do not rely on a master key
  as the app's long-term access control.

## Operations and cost

- Use synthetic prompts only. Do not log prompt/response bodies by default.
- Correlate request ID, classifier outcome, recovery reason, chosen deployment,
  latency, errors, and token usage across classification and generation.
- Track classifier tokens/cost separately from answer tokens/cost. Most requests
  make two model calls; classification adds latency and managed API charges.
- Define bounded input/output sizes and timeouts for classification, generation,
  and the full request. Start with retries disabled; surface upstream errors.
- Begin with text-only, non-streaming, single-turn requests. Conversation history,
  streaming, RAG, response caching, and production HA are out of scope.
- Agree a lab budget, configure alerts, and schedule teardown. Budget alerts
  are not a hard spending cap; AKS infrastructure also costs money while idle.

## Acceptance criteria for implementation

1. One browser interface answers both simple and complex prompts through AKS-hosted
   app -> LiteLLM -> Foundry, with no local model server.
2. Inspecting app configuration and outbound requests shows no Foundry keys,
   routing policy, tier selection, or client-assigned intent.
3. Only LiteLLM loads the routing policy and can access Foundry credentials.
4. A versioned synthetic prompt set covers all four tiers. Record observed routing,
   compare it with human-labeled expectations, and agree an accuracy threshold
   before claiming routing quality.
5. Gateway traces prove both answer deployments are exercised. Classifier calls
   are distinguishable from generation calls.
6. Changing only gateway policy and rolling out the gateway changes a test prompt's
   destination without changing or restarting the app.
7. Attempts to override the route or call concrete targets with the app credential
   are rejected; direct app-to-Foundry traffic is blocked.
8. Classifier failure visibly activates the documented heuristic recovery.
   Answer-endpoint failure returns an error without cross-model fallback.
9. Restarting the gateway preserves policy and credential access. Logs contain
   neither secrets nor prompt bodies.
10. Teardown removes only lab-owned billable resources and verifies their removal.

## Decisions before provisioning

- Azure subscription, AKS cluster region/network design, naming, and resource ownership.
- LiteLLM state mode (PostgreSQL for virtual-key enforcement and spend persistence
  vs. stateless config-only mode) and `429` retry policy.
- Tested LiteLLM release, `return_raw_model_name` / header behavior, and alias authorization.
- Classification rubric, evaluation prompts, routing accuracy target, and whether
  heuristic recovery meets the lab's requirements.
- Latency/concurrency targets, token limits, budget, and teardown schedule.

No deployment commands are provided yet: those depend on these choices and a
verified gateway configuration.

## References

- [Scenario 1](../scenario-01-local-ai-hosting/README.md)
- [LiteLLM automatic routing](https://docs.litellm.ai/docs/proxy/auto_routing)
- [LiteLLM Azure OpenAI integration](https://docs.litellm.ai/docs/providers/azure)
- [AKS Workload Identity](https://learn.microsoft.com/en-us/azure/aks/workload-identity-overview)
- [AKS Key Vault Secrets Store CSI driver](https://learn.microsoft.com/en-us/azure/aks/csi-secrets-store-driver)
