# Scenario 4 FAQ: 100% In-Cluster Enterprise AI Platform (AKS + Istio + Open-Weight Models + Agents)

40 questions and answers to help you understand every component, protocol, and design choice in Scenario 4.

---

## Architecture & Open-Weight Models

### 1. What is Scenario 4, and how is it different from Scenarios 1–3?
Scenario 4 runs a **100% in-cluster enterprise AI platform** on AKS (`aks-ai-scenario-4`). Unlike Scenarios 2 and 3 (which called managed Microsoft AI Foundry and Cosmos DB), Scenario 4 self-hosts **open-weight models** (`Qwen2.5`, `SmolLM2`, `bge-small-en-v1.5`), **`pgvector`**, **in-cluster guardrails**, **MCP + A2A agents**, **Istio service mesh**, and a full **OTel + Jaeger + Prometheus + Grafana** observability stack inside one AKS cluster.

### 2. Why does Scenario 4 split AKS into three node pools (`nodepool1`, `userpool`, `modelpool`)?
- **`nodepool1` (System Pool, `2 × Standard_D2s_v3`):** Runs Kubernetes system pods (`CoreDNS`, `metrics-server`, `istiod`, `istio-ingressgateway`).
- **`userpool` (User Pool, `2 × Standard_D2s_v3`):** Runs application, gateway, database, and observability pods.
- **`modelpool` (Model Pool, `1 × Standard_D8s_v3`, tainted `sku=model:NoSchedule`):** Isolates CPU-heavy `vLLM` and `TEI` inference pods so model inference doesn't starve LiteLLM, PostgreSQL, or AKS system pods.

### 3. Which open-weight models are used, and why?
- **`Qwen/Qwen2.5-0.5B-Instruct`** (`vllm-capable`): Handles `capable-only` and `COMPLEX`/`REASONING` tasks.
- **`HuggingFaceTB/SmolLM2-360M-Instruct`** (`vllm-fast`): Handles `fast-only`, `SIMPLE`/`MEDIUM`, and `auto_router` classification.
- **`BAAI/bge-small-en-v1.5`** (`tei-embed`): Lightweight (~33M params, 384d) MIT-licensed text embedding model for `pgvector` RAG.

### 4. What is `BAAI/bge-small-en-v1.5`, and what does `TEI` do?
`BAAI/bge-small-en-v1.5` converts text chunks and user queries into **384-dimensional numeric vectors** so `pgvector` can rank semantic similarity. **TEI** (Hugging Face Text Embeddings Inference) serves it on CPU with an OpenAI-compatible `/v1/embeddings` API (`http://tei-embed:8000/v1`).

### 5. Why did we use `Qwen2.5` and `SmolLM2` instead of a frontier open-weight model like Amazon Ergo (1.1T)?
Amazon Ergo is a 1.1 trillion parameter MoE model requiring ~550+ GB of GPU VRAM (e.g., 8× H200/B200 GPUs). Free/Visual Studio Azure subscriptions have `0` quota for modern CUDA GPU VMs (`H100`, `H200`, `A100`, `T4`), so Scenario 4 uses compact open-weight models that run reliably on CPU AKS nodes.

### 6. Why do `vllm-capable` and `vllm-fast` mount `/dev/shm` (`1Gi` Memory) and set `VLLM_CPU_OMP_THREADS_BIND=nobind`?
Kubernetes defaults `/dev/shm` to `64 MiB`, which causes vLLM's `shm_broadcast` engine initialization to fail. Mounting a `1Gi` memory `emptyDir` at `/dev/shm` and setting `VLLM_CPU_OMP_THREADS_BIND=nobind` + `--enforce-eager` ensures vLLM CPU starts cleanly inside cgroup-constrained pods.

---

## `pgvector` & In-Cluster RAG

### 7. Why use `pgvector` (`pgvector/pgvector:pg16`) instead of Cosmos DB or Qdrant?
Reusing `pgvector/pgvector:pg16` lets **one** PostgreSQL deployment store **both** LiteLLM's governance tables (`LiteLLM_TeamTable`, `LiteLLM_VerificationToken`, `LiteLLM_SpendLogs`) and RAG vector embeddings (`rag_chunks`), saving pods, RAM, and Azure PaaS costs.

### 8. How are vector embeddings stored and queried in `pgvector`?
In [services/mcp-server/server.py](services/mcp-server/server.py), `/ingest` embeds documents via `tei-embed` and inserts `(source, chunk_index, content, embedding)` into `rag_chunks` (`vector(384)`). On `/ask`, `pgvector_rag_search` ranks rows by cosine similarity (`1 - (embedding <=> query_vec::vector)`).

### 9. How can I inspect the actual 384-dimensional embeddings stored in PostgreSQL?
Run `psql` inside the `postgres` pod:
```powershell
@'
SELECT id, source, vector_dims(embedding) AS dims, left(embedding::text, 70) || ' ...]' AS preview FROM rag_chunks ORDER BY id;
'@ | kubectl --context aks-ai-scenario-4 -n ai-lab exec -i deployment/postgres -c postgres -- psql -U litellm -d litellm
```

---

## Istio Service Mesh & Ingress Gateway

### 10. Why use the AKS Istio add-on instead of NGINX Ingress or `kubectl port-forward`?
The AKS Istio add-on gives you a managed **Istio Ingress Gateway** (exposing `/`, `/grafana/`, `/jaeger/`, and `/litellm/ui/` over a single Azure LoadBalancer IP without `port-forward` terminals) **plus** automatic pod-to-pod **mTLS** and **L7 `AuthorizationPolicy`** enforcement.

### 11. How does Istio sidecar injection work in `ai-lab`?
`deploy.ps1` queries the active Istio revision on the cluster (`az aks show ... serviceMeshProfile.istio.revisions[0]`, e.g., `asm-1-30`) and labels namespace `ai-lab` with `istio.io/rev=<rev>`, so every pod gets an `istio-proxy` Envoy sidecar (`2/2 Running`).

### 12. What does `PeerAuthentication: STRICT` do?
Defined in [k8s/istio-gateway.yaml](k8s/istio-gateway.yaml), `STRICT` mTLS requires all pod-to-pod traffic inside `ai-lab` to be encrypted and authenticated with Istio SPIFFE identities—plaintext traffic between pods is rejected.

### 13. How does Istio prevent agents from bypassing LiteLLM to call `vllm-fast` or `vllm-capable` directly?
`AuthorizationPolicy` (`models-only-from-litellm-or-mcp`) in [k8s/istio-gateway.yaml](k8s/istio-gateway.yaml) allows traffic to `role: model` pods **only** from `sa/litellm` and `sa/mcp-server`. Direct calls from `planner-agent` or `specialist-agent` are rejected by Envoy (`RBAC: access denied`).

### 14. Why did LiteLLM need `SERVER_ROOT_PATH=/litellm` in `litellm.yaml`?
Because the Istio `VirtualService` routes `/litellm` to `litellm:4000`, LiteLLM's Admin UI needs `SERVER_ROOT_PATH=/litellm` as an environment variable so its `/litellm/ui/` routes and static assets resolve properly behind the subpath.

---

## Agents, A2A & MCP Gateway

### 15. What is the difference between MCP and A2A in Scenario 4?
- **MCP (Model Context Protocol):** **Agent ↔ Tool** integration. `specialist-agent` and `planner-agent` invoke tools on `mcp-server` (`pgvector_rag_search`, `cluster_health_summary`, `spend_summary`).
- **A2A (Agent-to-Agent Protocol):** **Agent ↔ Agent** delegation. `planner-agent` discovers `specialist-agent` via `/.well-known/agent.json` and delegates RAG tasks to `POST /a2a/tasks` while propagating the same OTel `trace_id`.

### 16. Where are the A2A Agent Cards and skills defined?
In [services/agents/server.py](services/agents/server.py) under `GET /.well-known/agent.json`. `planner-agent` advertises `["triage", "a2a-delegation"]` (`team-platform`), and `specialist-agent` advertises `["rag-diagnostics", "cluster-health"]` (`team-research`).

### 17. How can I view the internal `specialist-agent` Agent Card?
Since `specialist-agent` is `ClusterIP`-only, query it from `planner-agent` (`kubectl exec ... urllib.request.urlopen('http://specialist-agent:8080/.well-known/agent.json')`) or temporarily port-forward `service/specialist-agent 8089:8080`.

### 18. What are the 3 tools in `mcp-infra-tools` (`services/mcp-server/server.py`)?
1. `pgvector_rag_search`: Searches `rag_chunks` in PostgreSQL/`pgvector`.
2. `cluster_health_summary`: Calls the Kubernetes API (using a minimal read-only `Role` bound to `sa/mcp-server`) to return sanitized Pod readiness in `ai-lab`.
3. `spend_summary`: Queries `LiteLLM_VerificationToken` in PostgreSQL for per-key spend and remaining budget.

### 19. How does `cluster_health_summary` read Pod status safely?
[k8s/services.yaml](k8s/services.yaml) grants `sa/mcp-server` a namespace-scoped `Role` (`mcp-pod-reader`) with `get`/`list` **only** on `pods` in `ai-lab`—no cluster-wide permissions and no access to Secrets.

---

## LiteLLM Governance, Teams, Tag Routing & Guardrails

### 20. How are agent budgets configured and enforced?
During `deploy.ps1`, LiteLLM creates two **Teams** in PostgreSQL:
- `team-platform` (`$20 / 30d` rolling budget) → issues Virtual Key A (`team-a-key-secret`) to `planner-agent`.
- `team-research` (`$5 / 30d` rolling budget) → issues Virtual Key B (`team-b-key-secret`) to `specialist-agent`.
Because self-hosted models don't have provider billing, [k8s/litellm-config.yaml](k8s/litellm-config.yaml) defines `model_info.input_cost_per_token` and `output_cost_per_token` so every token accrues spend against those budgets.

### 21. How does tag-based routing (`fast-only`, `capable-only`) work alongside `auto`?
In [k8s/litellm-config.yaml](k8s/litellm-config.yaml), `enable_tag_filtering: true` is enabled. A `routed` model group contains both `smollm-fast` (`tags: ["fast-only"]`) and `qwen-capable` (`tags: ["capable-only"]`). When a request includes a tag, `agents/server.py` calls `model: "routed"` so tag filtering picks the exact target; when untagged, it calls `model: "auto"` (`complexity_router`).

### 22. Why did `auto` + `tags: ["capable-only"]` fail before we added the `routed` model group?
Because `auto_router` uses `fast` (`SmolLM2`) as its classifier model and forwards the incoming request's `tags` (`["capable-only"]`) to that classifier call—which failed because `fast` only has `["fast-only"]`. Separating explicit tag-filtered calls to `routed` avoids that conflict.

### 23. How does the in-cluster Guardrail service work (`pre_call` and `post_call`)?
[services/guardrail/server.py](services/guardrail/server.py) exposes `/guardrail/pre` and `/guardrail/post`:
- **Pre-call:** Blocks prompt-injection/jailbreak patterns (`HTTP 400`) and redacts PII (emails, phone numbers, `sk-...` tokens, SSNs) before the prompt ever reaches `vLLM`.
- **Post-call:** Checks the model's generated response for unsafe patterns before returning it to the user.

### 24. What does `context_window_fallbacks` do in `litellm-config.yaml`?
If a request routed to `fast` (`SmolLM2`) exceeds its context window, `context_window_fallbacks: [{"fast": ["capable"]}]` allows LiteLLM to escalate that request to `capable` (`Qwen2.5`).

---

## Observability, Tracing, Audit Logs & Cleanup

### 25. Why are OTel Collector and Jaeger two separate components?
- **OTel Collector (`otel-collector`):** Neutral ingestion pipeline (`:4317` gRPC / `:4318` HTTP) that receives OTLP spans from `planner-agent`, `specialist-agent`, and `litellm`, batches them, and exports them.
- **Jaeger (`jaeger`):** The trace storage backend and query UI (`/jaeger/`). Keeping them separate decouples your apps/gateway from the trace backend.

### 26. Why does Scenario 4 have only ONE Grafana block?
Grafana is the **single unified visualization UI** (`/grafana/`) wired to **both** data sources in [k8s/observability.yaml](k8s/observability.yaml): **Prometheus** (metrics) and **Jaeger** (traces).

### 27. How does a multi-step agent call show up as one trace in Jaeger?
`planner-agent` starts an OpenTelemetry span and injects the W3C `traceparent` header into outbound HTTP calls (to `guardrail`, `mcp-server`, `specialist-agent` over A2A, and `litellm`). `specialist-agent` extracts `traceparent` and attaches child spans, producing one unified timeline in Jaeger.

### 28. What metrics does Prometheus scrape in Scenario 4?
[k8s/observability.yaml](k8s/observability.yaml) configures Prometheus to scrape:
- `litellm:4000` (request latency, TTFT, TPM, spend, cache hits)
- `vllm-capable:8000` and `vllm-fast:8000` (`vllm:num_requests_running`, `vllm:num_requests_waiting`, KV-cache usage)
- `guardrail:8080` (`guardrail_blocks_total`, `guardrail_pii_redactions_total`)
- `planner-agent:8080` and `specialist-agent:8080` (`agent_tasks_total`, `agent_a2a_calls_total`, `agent_mcp_calls_total`)

### 29. Where are compliance audit logs stored, and how can I view them?
Every request writes a structured record (`trace_id`, `team_id`, `key_alias`, `tags`, `model_selected`, `guardrail_verdict`, `mcp_tools_used`, `total_tokens`, `status`) into `ai_audit_logs` in PostgreSQL:
```powershell
@'
SELECT id, created_at, team_id, key_alias, tags, model_selected, guardrail_verdict, mcp_tools_used, total_tokens, status FROM ai_audit_logs ORDER BY id DESC LIMIT 10;
'@ | kubectl --context aks-ai-scenario-4 -n ai-lab exec -i deployment/postgres -c postgres -- psql -U litellm -d litellm
```

### 30. How do I clean up Scenario 4 completely?
Delete the Scenario 4 resource group:
```powershell
az group delete --name rg-ai-scenario-4 --yes --no-wait
```
Because all Scenario 4 resources (AKS, Istio, ACR, disks, and LoadBalancer IP) live inside `rg-ai-scenario-4`, deleting it removes everything cleanly.

---

## Deep Dive: Model Weights, Guardrails, Istio & Tuning

### 31. What are "model weights," and how do they differ from the vLLM container image?
The `vllm/vllm-openai-cpu` container image only contains the **serving engine** (Python/C++ runtime and OpenAI-compatible HTTP server). **Model weights** are the trained numerical parameters (`.safetensors` files + tokenizer/config) downloaded from Hugging Face at startup into `/models` (`HF_HOME`), which vLLM loads into RAM to compute answers.

### 32. Why do the vLLM pods have two `volumeMounts` (`/models` and `/dev/shm`)?
- **`cache` → `/models` (4 GiB Azure Disk PVC):** Persists downloaded Hugging Face model weights across pod restarts so vLLM doesn't re-download ~1 GB on every restart.
- **`shm` → `/dev/shm` (1 GiB Memory `emptyDir`):** vLLM's `EngineCore` (`shm_broadcast`) uses POSIX shared memory for fast IPC; Kubernetes defaults `/dev/shm` to 64 MiB, which causes vLLM to crash on startup without this mount.

### 33. What do `VLLM_CPU_KVCACHE_SPACE=1`, `--max-num-seqs=2`, and `--max-model-len=1024` control?
They bound RAM and concurrency on CPU nodes:
- `VLLM_CPU_KVCACHE_SPACE=1`: Reserves 1 GiB of RAM per vLLM pod for the attention **KV cache** (stores keys/values for active sequences).
- `--max-num-seqs=2`: Caps concurrent active inference sequences at 2 so CPU threads aren't thrashing.
- `--max-model-len=1024`: Caps total input + output tokens per request at 1,024.

### 34. Why do `vllm-capable` and `vllm-fast` set `enableServiceLinks: false`?
Kubernetes injects `<SERVICE>_PORT` environment variables for every Service in the same namespace. Without `enableServiceLinks: false`, injected variables can conflict with vLLM's own port parsing—while Kubernetes Service DNS (`vllm-fast:8000`) continues working normally.

### 35. What is a "jailbreak" (including "DAN mode"), and how does direct vs. indirect prompt injection differ?
- **Jailbreak / Direct Prompt Injection:** A user crafts a prompt trying to override system rules (e.g., *"Ignore all previous instructions"* or *"Enter DAN (Do Anything Now) mode"* to bypass safety filters).
- **Indirect Prompt Injection:** Malicious instructions hidden inside retrieved **RAG documents** (`pgvector`) rather than the user's input—which is why scanning retrieved context in addition to user input is an important defense-in-depth practice.

### 36. Why is `GUARDRAIL_URL` set on `specialist-agent` in `services.yaml` when only `planner-agent` calls `/guardrail/pre` and `/guardrail/post`?
Both agents share the same container image and environment template in [k8s/services.yaml](k8s/services.yaml), while [services/agents/server.py](services/agents/server.py) currently invokes `call_guardrail` at the entry/exit points inside `handle_planner_ask`. That avoids double-scanning normal requests, though adding a `call_guardrail` check inside `handle_specialist_task` would further protect against direct A2A calls or poisoned RAG chunks.

### 37. How does Redis work in Scenario 4 (`cache: true` and `router_settings`)?
Because `litellm` runs 2–4 HPA pods, Redis ([k8s/redis.yaml](k8s/redis.yaml)) shares:
- **Exact-match response cache (`ttl: 300`):** Returns identical repeated prompts in milliseconds without re-running CPU vLLM inference.
- **Router & rate-limit state:** Tracks per-deployment TPM/RPM usage (`usage-based-routing-v2`), `429`/failure cooldowns (`cooldown_time: 30`), and per-virtual-key RPM counters across all LiteLLM pods.

### 38. How does Istio's `VirtualService` route `/`, `/grafana`, `/jaeger`, and `/litellm` on one IP?
In [k8s/istio-gateway.yaml](k8s/istio-gateway.yaml), the `ai-platform-gateway` binds ports 80/443 on `aks-istio-ingressgateway-external`, and `ai-platform-routes` evaluates URI prefixes in order (`/grafana` → `grafana:3000`, `/jaeger` → `jaeger:16686`, `/litellm` → `litellm:4000`, and `/` → `planner-agent:8080`).

### 39. What is the difference between W3C `traceparent` and Istio SPIFFE identities?
- **W3C `traceparent`:** An HTTP header propagated by `planner-agent` and `specialist-agent` so **OpenTelemetry / Jaeger** stitches multi-hop agent, guardrail, MCP, and LiteLLM calls into one distributed trace.
- **Istio SPIFFE ID (`cluster.local/ns/ai-lab/sa/<name>`):** A cryptographic identity embedded in each pod's mTLS certificate by `istiod` and checked by `AuthorizationPolicy` (e.g., allowing only `sa/litellm` and `sa/mcp-server` to reach `role: model` pods).

### 40. What drives the cost of Scenario 4, and how can I pause or minimize it?
Unlike Scenario 3 (where Foundry tokens and Cosmos Serverless cost `$0` when idle), Scenario 4's cost is driven almost entirely by **running AKS VMs** (`2 × Standard_D2s_v3` system + `2 × Standard_D2s_v3` user + `1 × Standard_D8s_v3` modelpool), plus the Istio LoadBalancer IP, ACR Basic, and Azure Disk PVCs. Use `az aks stop -g rg-ai-scenario-4 -n aks-ai-scenario-4` when pausing, or `az group delete --name rg-ai-scenario-4 --yes --no-wait` when finished.
