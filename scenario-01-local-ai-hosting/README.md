# Scenario 1: Two Apps, Intent-Based LLM Routing

![Hosting: local kind](https://img.shields.io/badge/Hosting-local_kind-326CE5)
![Models: open-weight](https://img.shields.io/badge/Models-open--weight-1a7f37)
![Inference: CPU only](https://img.shields.io/badge/Inference-CPU_only-555555)
![Gateway: Portkey](https://img.shields.io/badge/Gateway-Portkey-635BFF)
![Scope: learning lab](https://img.shields.io/badge/Scope-learning_lab-orange)

Run a local AI hosting lab in `kind` using **self-hosted open-weight models**
(`Qwen/Qwen2.5-0.5B-Instruct` and `HuggingFaceTB/SmolLM2-360M-Instruct`). Two apps
use different instructions and models: **Concept Explainer** explains
infrastructure concepts using Qwen; **Text Summarizer** summarizes changes using
SmolLM2. Portkey chooses the backend. No Azure subscription or paid model API is
required.

## Architecture

![Scenario 1 Architecture: Intent-Based Routing to Two LLMs](architecture.png)

Five single-replica Deployments run in namespace `ai-lab`: two apps, a self-hosted
Portkey gateway, and two CPU-only vLLM model servers. Browsers access apps through
loopback port-forwards; in-cluster traffic uses Kubernetes Service DNS.

### How routing works

| App / gateway metadata | Selected backend | Serving alias |
| --- | --- | --- |
| Concept Explainer: `intent=explain` | Qwen | `qwen-explain-model` |
| Text Summarizer: `intent=summarize` | SmolLM2 | `smollm-summary-model` |
| Missing/unknown intent | Qwen (documented default) | `qwen-explain-model` |

1. Browser sends `POST /ask` with a prompt.
2. The [app server](app/server.py) validates it, adds app-specific instructions,
   fixed intent, and a request ID, then calls Portkey's `/v1/chat/completions`.
3. Portkey evaluates the policy and forwards to the selected vLLM backend,
   replacing the `intent-router` model placeholder with its serving alias.
4. The app returns `app`, `model`, `answer`, `usage`, and `request_id`.

The [routing ConfigMap](k8s/routing.yaml) is mounted into **both apps, not Portkey**.
Apps read it at startup and send the policy in `x-portkey-config` and intent in
`x-portkey-metadata` on each request. This is inline configuration, not a hosted
Config ID or gateway-enforced policy. Rerun [deploy.ps1](deploy.ps1) after policy
edits to restart both apps. Keep it free of secrets; `not-used` is only an API-key
placeholder for unauthenticated local vLLM.

Intent is fixed by the app, not inferred from prompt text, and extra user body
fields cannot override routing. The default route handles missing/unknown intent,
not inference failures. Model assignments are learning choices, not trained
specializations; apps do not maintain conversation history.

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

| Backend | CPU request / limit | RAM request / limit |
| --- | --- | --- |
| Qwen | 4 / 4 | 4 / 6 GiB |
| SmolLM2 | 2 / 2 | 3 / 5 GiB |

Previously tested with AVX-512/BF16 support, 16 logical CPUs, and about 15.3 GiB
Linux VM memory; this is not a universal minimum. Check available resources and
rollout headroom without automatically increasing shared-host allocations.
Windows Python and Docker Desktop's built-in Kubernetes are not required.

## Files

<details>
<summary>Expand the component and file guide</summary>

| File | Purpose |
| --- | --- |
| [deploy.ps1](deploy.ps1) | Creates/reuses the lab cluster, builds/loads the app image, applies manifests, and waits for readiness. |
| [test.ps1](test.ps1) | Inference smoke tests and optional gateway/model recovery tests. |
| [app/server.py](app/server.py) | Shared HTTP server with different instructions per app. |
| [app/index.html](app/index.html) | Browser prompt form, answers, and request details for both apps. |
| [k8s/app-settings.yaml](k8s/app-settings.yaml) | Gateway URL and mounted routing-config path. |
| [k8s/routing.yaml](k8s/routing.yaml) | Shared conditional policy, target URLs, model overrides, and Qwen default. |
| [k8s/vllm-explain.yaml](k8s/vllm-explain.yaml) | Qwen Deployment (`vllm-explain`), Service, and existing cache PVC. |
| [k8s/vllm-summarize.yaml](k8s/vllm-summarize.yaml) | SmolLM2 Deployment, Service, and separate cache PVC. |
| [k8s/portkey.yaml](k8s/portkey.yaml) | Gateway Deployment and Service. |
| [k8s/concept-explainer.yaml](k8s/concept-explainer.yaml) | Concept Explainer Deployment and Service. |
| [k8s/text-summarizer.yaml](k8s/text-summarizer.yaml) | Text Summarizer Deployment and Service. |

</details>

## Run the lab

### 1. Deploy

Run in PowerShell:

```powershell
Set-Location C:\github-repos\learn-ai-apps\scenario-01-local-ai-hosting
.\deploy.ps1
```

The script creates/reuses the lab cluster, builds/loads the app image, applies
manifests, and waits up to 30 minutes per Deployment. It targets only
`kind-ai-scenario-1` and restores any previously selected context after cluster
creation. Redeploying rebuilds and restarts the apps.

<details>
<summary>Upgrade and rollback notes for existing installations</summary>

The `ai-scenario-app:2` upgrade renames Qwen to `vllm-explain`, reuses its
`model-cache` PVC, and stops the legacy model Pod before replacement to avoid
overlapping copies. Expect a brief interruption. Superseded resources are removed
after replacements are ready; subsequent model updates use `Recreate`.

Full rollback requires restoring the old app image, settings, gateway host
allowlist, and Qwen alias together; an image-only rollback is insufficient.

</details>

### 2. Verify

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab get pods,svc,pvc
.\test.ps1
```

Expect five ready Pods and two bound cache PVCs. Tests check distinct model
identities, concurrent app inference, intent/default routing, blocked user routing
overrides, and rejection of invalid prompts and untrusted hosts.

Optional recovery test:

```powershell
.\test.ps1 -IncludeRecovery
```

This stops/restores Portkey, then each model backend, checking errors, isolation,
and recovery without fallback. Restoration runs in `finally` blocks.
Use returned model identities, request IDs, and backend evidence to verify routing,
not answer wording.

### 3. Ask the apps

Run each port-forward in a separate terminal to use both apps side by side:

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab port-forward --address 127.0.0.1 service/concept-explainer 8081:8080
```

```powershell
kubectl --context kind-ai-scenario-1 -n ai-lab port-forward --address 127.0.0.1 service/text-summarizer 8082:8080
```

Open [Concept Explainer](http://127.0.0.1:8081) or
[Text Summarizer](http://127.0.0.1:8082), edit the prompt, and click **Ask AI**.
The page displays the answer or error, returned model, and expandable response
details. Stop port-forwards with Ctrl+C when finished.

## Key settings and boundaries

- **Models:** `Qwen/Qwen2.5-0.5B-Instruct` and
  `HuggingFaceTB/SmolLM2-360M-Instruct` (both Apache-2.0). Model revisions and
  vLLM/gateway image digests are pinned in the manifests.
- **Capacity:** BF16, 1 GiB KV cache, 1,024-token context, two concurrent model
  sequences, and at most 100 output tokens per app request.
- **Storage:** each backend has a 4 GiB cache PVC inside the kind node. Pod restarts
  retain it; deleting the cluster loses it. Memory-backed shared storage also
  contributes to Pod memory use. Qwen uses `model-cache`; SmolLM2 uses
  `summary-model-cache`.
- **Portkey:** pinned standalone gateway `1.15.2` trusts only
  `vllm-explain.ai-lab.svc.cluster.local` and
  `vllm-summarize.ai-lab.svc.cluster.local` as custom hosts. This setting is not an
  outbound firewall or a guarantee about other editions.
- **Lab only:** no authentication, tenant isolation, NetworkPolicy, TLS, token
  quotas, billing, response caching, or availability guarantee. Connected workloads
  can reach vLLM directly; internal `ClusterIP` Services are not a security boundary.
- **Failures:** retries are explicitly disabled for these app requests; no
  fallback model is configured. Upstream requests time out after 120 seconds;
  errors return `502`/`503`/`504` with request IDs.
  Separate model Pods still share the node's CPU, RAM, disk, and failure domain.
- **Health:** badges describe configuration, not live health. App `/health`
  checks the process; only inference verifies the full chain. vLLM readiness
  checks whether the model server can serve requests.
- **Data and accuracy:** use synthetic prompts only; both tiny models can give
  incorrect answers. Apps log request IDs without prompts, but gateway/model
  logging may differ.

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

Confirm other clusters remain. This deletes model caches, not downloaded Docker
images. Do not prune unrelated resources.

## References

- [vLLM CPU requirements](https://docs.vllm.ai/en/stable/getting_started/installation/cpu/)
- [Qwen model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)
- [SmolLM2 model card](https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct)
- [Portkey gateway](https://portkey.ai/docs/product/ai-gateway)
- [Pinned gateway trusted-host implementation](https://github.com/Portkey-AI/gateway/blob/ca7712947ec8c0887803990b746740d36011c697/src/middlewares/requestValidator/index.ts)
