# Scenario 1 FAQ: Two Apps, Intent-Based LLM Routing

20 questions and answers to help you understand how Scenario 1 works, why each component exists, and what its boundaries are.

---

## Architecture & Goals

### 1. What is Scenario 1, and what does it teach?
Scenario 1 is a local Kubernetes (`kind`) AI hosting lab with **two** user-facing apps (**Concept Explainer** and **Text Summarizer**), **Portkey** as an in-cluster LLM gateway, and **two CPU-only vLLM** model servers (**Qwen2.5-0.5B-Instruct** and **SmolLM2-360M-Instruct**). It teaches the request path `App → Gateway → Model Server` without requiring an Azure subscription, GPU, or paid API keys.

### 2. Why are there two separate apps (`concept-explainer` and `text-summarizer`)?
Both run the same container image ([app/server.py](app/server.py)) with different `APP_NAME` environment variables. Each app adds its own system instructions and fixed intent (`explain` vs. `summarize`) so you can see how a single gateway routes different workloads to different backend models.

### 3. Does Portkey sit in front of the apps or behind them?
Portkey sits **inside the cluster** behind the apps (`Browser → App → Portkey → vLLM`), not as a public ingress in front of the apps and not as the hosted Portkey cloud service. Browsers reach the apps via loopback `kubectl port-forward`.

### 4. Why use `kind` and CPU-only vLLM instead of Azure or a GPU?
Running locally in `kind` lets you learn Kubernetes manifests, Service DNS, ConfigMaps, PVCs, and gateway routing with zero cloud spend or GPU quota requirements. The trade-off is slower CPU inference (up to ~2 minutes) and small model quality.

---

## Routing & Portkey

### 5. How does Portkey decide which model handles each request?
Portkey evaluates a conditional routing policy ([k8s/routing.yaml](k8s/routing.yaml)) on `x-portkey-metadata`:
- `intent == "explain"` → `vllm-explain` (Qwen)
- `intent == "summarize"` → `vllm-summarize` (SmolLM2)
- Missing or unknown intent → defaults to `vllm-explain` (Qwen)

Portkey does **not** classify or inspect the prompt text in Scenario 1; intent is fixed by which app you call.

### 6. Why is the `llm-routing` ConfigMap mounted into the apps instead of the Portkey pod?
Scenario 1 uses Portkey's **per-request inline configuration**. Each app reads `routing.json` at startup and sends it in the `x-portkey-config` header on every request alongside `x-portkey-metadata`. Mounting the file directly into the Portkey pod alone would not make Portkey load it. Because the apps supply the policy, policy edits require restarting both apps (`.\deploy.ps1`).

### 7. What is the `intent-router` model placeholder in `server.py`?
[app/server.py](app/server.py) sends `"model": "intent-router"` in the request body. Portkey's routing target config sets `override_params.model` to `qwen-explain-model` or `smollm-summary-model`, replacing the placeholder before forwarding to vLLM.

### 8. Can a user override the intent or target model in the request body?
No. [app/server.py](app/server.py) only reads `prompt` from the browser's JSON body and builds a fresh request to Portkey with fixed `x-portkey-metadata`, `x-portkey-config`, and `"model": "intent-router"`. Extra user fields cannot change the route.

### 9. What happens if Portkey receives a missing or unknown intent?
The conditional policy's `"default": "explain"` sends missing/unknown-intent requests to `vllm-explain` (Qwen). This is a **default route for unmatched metadata**, not a fallback when a backend fails.

---

## Models & vLLM

### 10. Which models are used, and why are their revisions and image digests pinned?
The lab uses `Qwen/Qwen2.5-0.5B-Instruct` and `HuggingFaceTB/SmolLM2-360M-Instruct` (both Apache-2.0), with exact Hugging Face commit revisions and container image digests pinned in the manifests so redeployments are reproducible.

### 11. Do the different system instructions retrain or specialize the models?
No. System instructions only guide the prompt at inference time. Assigning Qwen to `explain` and SmolLM2 to `summarize` is a learning choice, not a trained specialization, and both tiny models can still produce inaccurate answers.

### 12. How do the two vLLM pods store downloaded model weights?
Each vLLM Deployment uses its own 4 GiB PersistentVolumeClaim (`model-cache` for Qwen and `summary-model-cache` for SmolLM2) inside the `kind` node. Pod restarts reuse the cached weights; deleting the `kind` cluster deletes the PVCs.

### 13. Why do the vLLM manifests set `enableServiceLinks: false`?
Kubernetes injects `<SERVICE>_PORT` environment variables for Services in the same namespace. Because the Service is named `vllm-*` or `portkey`, injected `*_PORT` variables can collide with vLLM's own port configuration parsing. Setting `enableServiceLinks: false` avoids that conflict while keeping Kubernetes DNS working.

---

## Failures, Testing & Security Boundaries

### 14. What happens if one model backend goes down—does Portkey fall back to the other?
No. Retries are set to `0` and no cross-model fallback is configured. If `vllm-explain` is down, **Concept Explainer** fails with an explicit error (`502`/`503`/`504`) while **Text Summarizer** continues working independently.

### 15. What does `test.ps1` verify, and what does `-IncludeRecovery` test?
[test.ps1](test.ps1) verifies model discovery, concurrent inference to both apps, direct Portkey intent/default routing, rejection of user routing overrides, and rejection of invalid prompts/untrusted hosts. Adding `-IncludeRecovery` temporarily scales down Portkey and each vLLM backend in turn (restoring them in `finally` blocks) to prove isolation and recovery without fallback.

### 16. Why is `api_key: "not-used"` in `routing.yaml`, and is that safe?
Portkey's OpenAI-compatible target schema requires an `api_key` field. Because local vLLM runs without authentication inside `kind`, `"not-used"` is a non-secret placeholder. Keep [k8s/routing.yaml](k8s/routing.yaml) free of real credentials.

### 17. Are internal `ClusterIP` Services a security boundary in this lab?
No. Any workload inside the cluster can reach the vLLM Services directly, and there is no authentication, TLS, or NetworkPolicy in Scenario 1. Portkey's `TRUSTED_CUSTOM_HOSTS` limits which custom hosts Portkey will forward to, but it is not an outbound firewall.

---

## Operations & Cleanup

### 18. Why does the lab need ~11 GiB of combined memory limits and 6 CPUs for the models?
`vllm-explain` requests 4 CPUs / 4 GiB RAM (limit 6 GiB) and `vllm-summarize` requests 2 CPUs / 3 GiB RAM (limit 5 GiB) to hold model weights, BF16 runtime overhead, and a 1 GiB KV cache each. Both model Deployments use `strategy: Recreate` so an update does not run two copies of the same model pod at once.

### 19. How do I update the routing policy or app code after deploying?
Edit [k8s/routing.yaml](k8s/routing.yaml) or files under [app/](app), then rerun [deploy.ps1](deploy.ps1). It rebuilds and loads the app image into `kind`, applies all manifests, restarts both app Deployments, and waits for all five Deployments to become ready.

### 20. How do I delete Scenario 1 without touching other `kind` clusters or Docker images?
Stop any running `kubectl port-forward` terminals, then delete only this lab's cluster:
```powershell
kind delete cluster --name ai-scenario-1
kind get clusters
```
This removes the cluster and its model-cache PVCs while leaving other `kind` clusters and host Docker images intact.
