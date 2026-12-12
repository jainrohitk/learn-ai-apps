# Scenario 1: Two Apps, Intent-Based LLM Routing

![Hosting: local kind](https://img.shields.io/badge/Hosting-local_kind-326CE5)
![Inference: CPU only](https://img.shields.io/badge/Inference-CPU_only-555555)
![Gateway: Portkey](https://img.shields.io/badge/Gateway-Portkey-635BFF)
![Scope: learning lab](https://img.shields.io/badge/Scope-learning_lab-orange)

Badges describe the lab configuration, not live health or test status.

Run a local AI hosting lab in kind. Two apps use different instructions and
models: **Concept Explainer** explains infrastructure concepts using Qwen;
**Text Summarizer** summarizes changes using SmolLM2. Portkey chooses the backend.
No Azure subscription or paid model API is required.

## Architecture

![Scenario 1 Architecture: Intent-Based Routing to Two LLMs](architecture.png)

Five Deployments run one replica each in `ai-lab`: the two apps, Portkey, and
two model servers. **Portkey sits inside the cluster** as a self-hosted
Deployment and internal Service, not a public gateway in front of the apps
or the hosted Portkey service. Browsers reach apps through loopback
port-forwards; apps and backends communicate through Kubernetes Service DNS.

| Component | Role |
| --- | --- |
| kind | Runs Kubernetes locally inside Docker. |
| Apps | Add app-specific instructions to your prompt and call Portkey. |
| Portkey | LLM gateway running inside the cluster; selects the backend using intent metadata. |
| vLLM backends | Each loads one model and exposes its inference API. |
| Qwen / SmolLM2 | Generate answers locally; files are downloaded from Hugging Face. |

**Why Portkey?** One entry point and a shared conditional routing policy.
Apps assign fixed intent, not backend URLs. Missing/unknown gateway intent
defaults to Qwen; this is not a fallback for failed inference.
Quotas, billing, response caching, and cross-model fallbacks are not configured.

Portkey and LiteLLM Proxy are alternatives at this layer. We retain the tested
Portkey image, not because it is universally preferred.
Different instructions do not retrain or specialize models. Requests share node capacity,
not automatic conversation history; apps must manage any history themselves.
The model/task assignments are learning choices, not proven specializations.

### Routing contract

<details>
<summary>Intent mapping and gateway configuration</summary>

| App / gateway metadata | Selected backend | Serving alias |
| --- | --- | --- |
| Concept Explainer: `intent=explain` | Qwen | `qwen-explain-model` |
| Text Summarizer: `intent=summarize` | SmolLM2 | `smollm-summary-model` |
| Missing/unknown intent | Qwen (documented default) | `qwen-explain-model` |

Intent comes from each app's fixed purpose, not an AI classifier. A general chat
app would need a separate intent-identification step.

Both apps read the same [routing ConfigMap](k8s/routing.yaml) at startup and send
its JSON in `x-portkey-config`, with fixed intent in `x-portkey-metadata`.
Portkey overrides the request's `intent-router` model placeholder with the
selected target's alias. Apps do not send single-target host/provider headers;
additional user body fields cannot override intent, model, or destination.

This is inline configuration, not a hosted Config ID. No remote configuration
service or paid account is needed. The target API key `not-used` is a schema
placeholder for local unauthenticated vLLM, not a credential.
Keep the policy versioned and free of secrets. ConfigMap edits require restarting
both apps; rerun [deploy.ps1](deploy.ps1) to activate them.

</details>

### Follow a request

1. Browser sends `POST /ask` to an app.
2. App validates the prompt, adds instructions and fixed intent, and creates a request ID.
3. Portkey evaluates the shared policy and selects the backend/model.
4. The selected vLLM server generates the answer locally.
5. App returns `app`, `model`, `answer`, `usage`, and `request_id`.

Request IDs are forwarded to the backend. The app rejects a missing/empty model
identity instead of substituting an alias; the browser displays the selected
model and response details.

## Prerequisites

- [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)
  running **Linux containers**; check licensing for your use.
- [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#installation) and
  [kubectl](https://kubernetes.io/docs/tasks/tools/install-kubectl-windows/).
- Compatible **x86-64 CPU/Linux backend** for the pinned vLLM CPU image and
  BF16 configuration. This is not a GPU lab.
- Enough Docker CPU/RAM for both models, other Pods, and Kubernetes.
  Model Pods together request **6 CPUs and 7 GiB RAM**, with **11 GiB combined
  memory limits**. Leave additional headroom for the system.
- Internet for images and model downloads: roughly **1.8 GB compressed vLLM
  image + 1 GB Qwen files + 0.7 GB SmolLM2 weights**, plus other files/images.

The initial implementation was tested with AVX-512/BF16 support and about
15.3 GiB Linux VM memory. This is not a universal minimum or a current health
check. Windows Python and Docker Desktop's built-in Kubernetes are not required.

| Backend | CPU request / limit | RAM request / limit |
| --- | --- | --- |
| Qwen | 4 / 4 | 4 / 6 GiB |
| SmolLM2 | 2 / 2 | 3 / 5 GiB |

The checked machine exposes 16 logical CPUs to Docker. Before running elsewhere,
check allocatable resources, startup/concurrent inference, disk, and rollout
headroom. Do not automatically increase shared-host resources.

## Files

<details>
<summary>Expand the component and file guide</summary>

| File | Purpose |
| --- | --- |
| [deploy.ps1](deploy.ps1) | Creates/reuses the lab cluster, builds/loads the app image, applies manifests, and waits for readiness. |
| [test.ps1](test.ps1) | Inference smoke tests and optional gateway/model recovery tests. |
| [app/server.py](app/server.py) | Shared HTTP server with different instructions per app. |
| [app/index.html](app/index.html) | Browser prompt form, answers, and request details for both apps. |
| [app/Dockerfile](app/Dockerfile) | Non-root app image. |
| [app/test_server.py](app/test_server.py) | App unit tests. |
| [k8s/00-namespace.yaml](k8s/00-namespace.yaml) | Namespace; applied first when processing the directory. |
| [k8s/app-settings.yaml](k8s/app-settings.yaml) | Gateway URL and mounted routing-config path. |
| [k8s/routing.yaml](k8s/routing.yaml) | Shared conditional policy, target URLs, model overrides, and Qwen default. |
| [k8s/vllm-explain.yaml](k8s/vllm-explain.yaml) | Qwen Deployment (`vllm-explain`), Service, and existing cache PVC. |
| [k8s/vllm-summarize.yaml](k8s/vllm-summarize.yaml) | SmolLM2 Deployment, Service, and separate cache PVC. |
| [k8s/portkey.yaml](k8s/portkey.yaml) | Gateway Deployment and Service. |
| [k8s/concept-explainer.yaml](k8s/concept-explainer.yaml) | Concept Explainer Deployment and Service. |
| [k8s/text-summarizer.yaml](k8s/text-summarizer.yaml) | Text Summarizer Deployment and Service. |

Manifests are grouped by component; shared settings are separate.

</details>

## Run the implemented lab

### 1. Deploy

Run in PowerShell:

```powershell
Set-Location C:\github-repos\ai-infra-hosting\scenario-01-local-ai-hosting
.\deploy.ps1
```

The script targets only `kind-ai-scenario-1`, applies the entire manifest
directory, and restores the previous kubectl context after creating a cluster
if one was selected. Redeploying rebuilds the apps and restarts their Pods.
First startup can take several minutes; readiness waits allow 30 minutes per
Deployment.

<details>
<summary>Upgrade and rollback notes for existing installations</summary>

The app image is now `ai-scenario-app:2`. Upgrading renames Qwen's Deployment
and Service to `vllm-explain` while reusing its `model-cache` PVC.
The script validates manifests, stops the legacy Qwen Pod to avoid overlapping
model copies, and removes the old resources after replacements are ready.
Expect a brief interruption during this one-time migration. Subsequent model
updates use `Recreate` to avoid overlapping old/new model Pods.
Renaming creates the new app resources first, then removes only the superseded
app Deployments and Services after their replacements are ready.

Full rollback requires restoring the old app image, settings, gateway host
allowlist, and Qwen alias together; an image-only rollback is insufficient.

</details>

### 2. Verify

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab get pods,svc,pvc
.\test.ps1
```

Expect five ready Pods (**concept-explainer, text-summarizer, portkey, vllm-explain,
vllm-summarize**) and two bound cache PVCs.

| Check | Expected result |
| --- | --- |
| Model discovery | Two distinct serving model identities. |
| Concurrent app requests | Concept Explainer returns Qwen; Text Summarizer returns SmolLM2, with answers and token usage. |
| Direct gateway requests | Both intents select their expected models; missing/unknown intent selects Qwen. |
| User routing overrides | Cannot change either app's route. |
| Invalid prompt / untrusted host | Explicit rejection. |

Optional recovery test:

```powershell
.\test.ps1 -IncludeRecovery
```

This temporarily stops Portkey, checks that both apps return `503`, restores
it, then stops/restores each model backend in turn. The affected app must fail
without fallback while the other still works; final tests verify recovery.
Restoration runs in `finally` blocks.

**Previously validated:** five ready Pods, both browser routes, eight unit tests,
concurrent inference, default routing, and gateway/backend failure recovery.
Both cache PVCs remained bound. This is not a current runtime health check.
Correlate request IDs and backend evidence; answer wording alone does not prove
routing, and successful inference does not prove answer accuracy.

### 3. Ask the apps

If you deployed before the browser page was added, rerun `.\deploy.ps1` to
rebuild and load the updated app image.

Start a port-forward for **Concept Explainer** and keep it running:

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab port-forward --address 127.0.0.1 service/concept-explainer 8081:8080
```

Open [Concept Explainer](http://127.0.0.1:8081) in your browser. Edit the prefilled prompt
and click **Ask AI**. Configuration badges show the app's fixed intent and expected
model; expand **How routing works** for the request path and its limitations.
The page shows the answer, errors, a returned-model badge after successful inference,
and expandable response details (`app`, `model`, `usage`, `request_id`).
These badges are text labels, not live backend health checks. Inference may take up to about
two minutes; a reachable page alone does not prove the AI chain works.

To try **Text Summarizer**, stop the first port-forward with Ctrl+C and run:

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab port-forward --address 127.0.0.1 service/text-summarizer 8082:8080
```

Open [Text Summarizer](http://127.0.0.1:8082). To compare apps side by side,
keep both port-forwards running in separate terminals.

Use synthetic prompts only; **both tiny models can give incorrect answers**.
Stop port-forwards with Ctrl+C when finished. The existing JSON `POST /ask`
API and automated tests are unchanged.

## Key settings and boundaries

- **Model:** `Qwen/Qwen2.5-0.5B-Instruct` (Apache-2.0), pinned revision
  `7ae557604adf67be50417f59c2c2f167def9a775`, and
  `HuggingFaceTB/SmolLM2-360M-Instruct` (Apache-2.0), revision
  `a10cc1512eabd3dde888204e902eca88bddb4951`. vLLM and gateway images are
  pinned by digest in their manifests.
- **Capacity:** BF16, 1 GiB KV cache, 1,024-token context, two concurrent model
  sequences, and at most 100 output tokens per app request.
- **Storage:** each backend has a 4 GiB cache PVC inside the kind node. Pod restarts
  retain it; deleting the cluster loses it. Memory-backed shared storage also
  contributes to Pod memory use. Qwen uses `model-cache`; SmolLM2 uses
  `summary-model-cache`.
- **Networking:** internal `ClusterIP` Services; manual port-forwards bind only
  to loopback. Services provide stable DNS names, not Pod IPs.
- **Portkey:** pinned standalone gateway `1.15.2` trusts only
  `vllm-explain.ai-lab.svc.cluster.local` and
  `vllm-summarize.ai-lab.svc.cluster.local` as custom hosts. This setting is not an
  outbound firewall or a guarantee about other editions.
- **Lab only:** no authentication, tenant isolation, NetworkPolicy, TLS, token
  quotas, or availability guarantee. Connected workloads can reach vLLM
  directly; internal Services are not a security boundary.
- **Failures:** retries are explicitly disabled for these app requests; no
  fallback model is configured. Upstream failures return errors, not fake answers.
  App upstream requests have a 120-second timeout; target configuration also
  bounds requests. Errors use the existing `502`/`503`/`504` paths with request IDs.
  Separate model Pods still share the node's CPU, RAM, disk, and failure domain.
- **Health:** app `/health` checks the app process, not end-to-end inference.
  vLLM readiness checks whether the model server can serve requests.
- **Logs:** apps log request IDs without prompts; gateway/model logging may
  differ. Use synthetic data, not organizational or sensitive information.

## Troubleshooting

<details>
<summary>Expand diagnostic commands and common symptoms</summary>

Inspect the failing workload before redeploying:

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab describe pods -l app=vllm-explain
kubectl --context kind-ai-scenario-1 -n ai-lab logs deployment/vllm-explain --tail=60
kubectl --context kind-ai-scenario-1 -n ai-lab logs deployment/vllm-summarize --tail=60
kubectl --context kind-ai-scenario-1 -n ai-lab logs deployment/portkey --tail=20
kubectl --context kind-ai-scenario-1 -n ai-lab logs deployment/concept-explainer --tail=20
```

| Symptom | Check |
| --- | --- |
| Cluster connection refused | Docker Desktop is running and `kind get clusters` lists the lab. |
| Image pull / model download failure | Registry / Hugging Face connectivity, respectively. |
| Pending Pod / `OOMKilled` | Available CPU/RAM, scheduling events, and memory limits. Do not blindly raise limits on a shared computer. |
| Context-length error | Shorten the prompt. |
| vLLM port parsing error | Keep `enableServiceLinks: false`; it avoids an injected `VLLM_PORT` conflict. DNS still works. |

</details>

### App unit tests

From this scenario folder, without installing Python:

```powershell
$app = Join-Path $PWD 'app'
docker run --rm --mount "type=bind,source=$app,target=/tests,readonly" -w /tests -e PYTHONDONTWRITEBYTECODE=1 python:3.12.12-slim-bookworm python -m unittest -v test_server
```

## Cleanup

Stop port-forwards, then delete **only this lab**:

```powershell
kind delete cluster --name ai-scenario-1
kind get clusters
```

Confirm the lab is absent and other clusters remain. Model cache is deleted;
downloaded Docker images remain on the host. No Docker pruning is needed.
Do not delete individual caches or prune unrelated resources to troubleshoot.

## References

- [vLLM CPU requirements](https://docs.vllm.ai/en/stable/getting_started/installation/cpu/)
- [Qwen model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)
- [SmolLM2 model card](https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct)
- [Portkey gateway](https://portkey.ai/docs/product/ai-gateway)
- [Pinned gateway trusted-host implementation](https://github.com/Portkey-AI/gateway/blob/ca7712947ec8c0887803990b746740d36011c697/src/middlewares/requestValidator/index.ts)
