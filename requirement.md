# Requirement: Learn and Build AI Inference Hosting on Azure

## 1. Objective

Build on existing Azure cloud infrastructure skills to learn how to deploy,
secure, operate, and cost-optimize AI inference applications.

The focus is **serving existing models**, not training models from scratch.
The outcome should be a reproducible hands-on lab and an evidence-based
comparison of managed model APIs versus self-hosted inference.

## 2. Decode the Original Keywords

| Keyword | Meaning and relevance to hosting |
| --- | --- |
| AI inference | Running a trained model against an input to produce an output. A chatbot calling a language model is one example. |
| LLM | Large language model: the model that processes prompts and generates text. It is not the chatbot UI or the hosting platform. |
| CPU / GPU | Compute used for inference. CPUs can run some small or quantized models; GPUs generally offer better performance for larger models and concurrent generation. Compatibility and memory requirements must be checked for the chosen runtime and model. |
| vLLM | An inference engine and model server, not a model. It loads supported model weights and exposes APIs, including OpenAI-compatible endpoints. Hardware support depends on its build and backend. |
| Hugging Face | A platform commonly used to obtain model weights, tokenizers, model cards, and licenses. Access to gated models may require approval and credentials. |
| Docker Hub | A container image registry. An image packages the serving software; model weights may be bundled separately or downloaded at startup. Do not assume every image includes a model. |
| Kubernetes / AKS | Kubernetes orchestrates containers; Azure Kubernetes Service manages the cluster platform. The operator still configures model serving, compute pools, storage, networking, scaling, and observability. |
| Open-weight model | A model whose trained weights are available under a license. Available weights do not automatically mean unrestricted use or fully open-source training code and data. |
| Closed/proprietary model | Commonly consumed through a provider API without access to its weights. Hosting the application does not mean hosting the model itself. |
| Tiny model | Informal shorthand for a small model, not an exact product or size. Select an explicit model ID, revision, parameter count, precision, and license. Small models are useful for learning, but may have limited quality. |
| LLM gateway | A layer in front of model endpoints that can centralize routing, credentials, usage tracking, limits, and resilience. It does not normally load model weights. |
| Portkey | The preferred LLM gateway for this lab, based on the original notes. Confirm which features are available in the selected hosted or self-hosted edition. |
| LiteLLM | An alternative model proxy/gateway. Understand its role, but implementing both gateways is outside the initial lab. |
| APIM | Azure API Management: an API governance layer that can provide authentication and policies, including supported LLM token controls. Optional here because some responsibilities overlap with Portkey. |
| RPM / TPM | Requests per minute / tokens per minute. Rate limits control traffic speed; a daily or monthly quota controls accumulated consumption. Provider limits and application limits are separate. |
| Token | A model-specific unit of text processing, not necessarily a word. Input and output tokens contribute to context usage and often to managed API pricing. |
| Tokenization | Converting text into token IDs before model processing. This is a processing step, not a universal separate billing item. |
| Prefill | Processing the input tokens and building attention state. Long prompts can increase time to first token and memory use. |
| Decode | Generating output tokens incrementally. This affects generation speed and total response time. |
| KV cache | Stored attention keys and values used to avoid repeating computation during generation. It consumes memory and affects concurrency. It is different from caching an entire response; provider prompt caching has its own rules. |
| Intent-based routing | Selecting a model based on request purpose, complexity, cost, or policy. It requires routing rules or a classifier; deploying a gateway alone does not establish semantic intent routing. |
| "LLM DB" | Ambiguous in the original notes. It could mean a vector database, response cache, routing catalog, or another product. Its identity and purpose must be clarified before including it. |

## 3. Correct the Architecture and Billing Assumptions

### Request flow

```text
Chat UI -> Application backend -> [Optional Azure APIM] -> Portkey gateway
                                                        |
                         +------------------------------+-------------------+
                         |                                                  |
                  Self-hosted endpoint                              Managed endpoint
                  vLLM on AKS                                       Azure model API
                         |
                  Loaded model weights
```

- In this design, the gateway is **in front of vLLM** on the request path,
  not behind it. APIM, if needed, is an outer API governance layer.
- The backend calls a model endpoint. vLLM loads the model during server
  initialization, rather than the chatbot loading weights on every request.
- AKS hosts the self-managed serving stack. A managed model API is operated
  by its provider; the application and gateway can still run in Azure.
- A database is not mandatory between the gateway and the model.
  If retrieval-augmented generation (RAG) is added later, the application
  typically retrieves relevant documents from a search/vector store before
  sending the augmented prompt to the model.
- Start with explicit routing by model alias or application policy.
  Treat semantic intent classification as a later extension.

### Cost model

Do not treat tokenization, prefill, and decode as three standard Azure AI
Foundry billing charges. They describe processing stages, not a universal
invoice structure.

- **Managed APIs:** pricing depends on the model, provider, deployment type,
  and region. Common dimensions include input/output tokens, cached tokens,
  or provisioned capacity. Verify the selected offer.
- **Self-hosting:** pay for allocated CPU/GPU capacity, including idle time,
  plus storage, networking, cluster-related charges, gateway services, and
  monitoring. Token counts are useful for allocation, but are not necessarily
  how Azure bills the underlying compute.
- **Comparison:** include operational effort, utilization, latency, throughput,
  and response quality. A lower token price alone does not prove lower total cost.
- **Cache:** distinguish runtime KV-cache memory from provider-billed prompt
  caching and gateway response caching. They have different behavior and costs.

## 4. Functional Requirements

1. Provide a minimal chat application with a backend that calls Portkey.
   Keep provider credentials out of the browser.
2. Deploy one explicitly selected, vLLM-compatible open-weight instruction
   model. Begin with a small model that fits the approved lab compute.
3. Package the serving runtime in a pinned container image and record the
   model revision, license, tokenizer, and chat template.
4. Deploy the self-hosted endpoint to AKS with appropriate CPU/GPU resources,
   health probes, model-download credentials, and a model-storage strategy.
5. Configure Portkey to route to the private vLLM endpoint and, in a later
   phase, one approved managed Azure model endpoint.
6. Identify each calling application using an authenticated identity or
   app-scoped credential. Enforce per-application RPM, TPM, and a token quota
   over a defined period; document reset behavior and accounting limitations.
7. Assign one authoritative enforcement layer for each limit. Validate
   support in the chosen gateway edition before committing to the design.
   Use APIM only if its additional capabilities justify it.
8. Track usage and estimated cost by application and model. Separate input,
   output, and cached-token usage where reported.
9. Implement explicit timeouts, bounded retries, and visible upstream errors.
   Do not silently substitute another model; any fallback must be opt-in,
   observable, and compatible with data and budget policies.

## 5. Operational Requirements

- **Security:** use TLS, least-privilege access, Azure Key Vault or an approved
  secret store, and workload identity where supported. Prevent callers from
  bypassing gateway limits by accessing model endpoints directly.
- **Data handling:** use synthetic prompts for the lab. Define prompt/response
  logging, retention, redaction, and approved data regions before real data.
- **Observability:** capture errors, request latency, time to first token,
  output tokens/second, queue depth, compute utilization, and model memory use.
  Avoid sensitive prompt contents in routine logs.
- **Capacity:** account for model weights, runtime overhead, context length,
  KV cache, and concurrency. Model file size alone is not a sizing estimate.
- **Scaling:** measure cold starts and model-loading time. Document a scaling
  approach based on queueing and inference metrics, not CPU utilization alone.
- **Cost controls:** agree a spending ceiling, configure budget alerts, and
  define scheduled teardown. Azure budget alerts are not a hard spending cap.
- **Reproducibility:** provide deployment configuration, pinned versions,
  setup instructions, and cleanup steps. Prefer existing Azure IaC skills.

## 6. Phased Learning and Implementation

| Phase | Hands-on work | Exit evidence |
| --- | --- | --- |
| 1. Fundamentals | Learn inference, tokens, context windows, model weights, CPU/GPU memory, and the request flow. | Explain which component hosts the app, routes requests, and runs the model. |
| 2. Single-server serving | Run a small supported model with vLLM on suitable local or Azure compute. Kubernetes is not needed yet. | A successful API response; record hardware, model, cold-start time, and basic latency. |
| 3. Azure hosting | Move the serving container to AKS; configure networking, storage, secrets, and observability. | Successful calls after a pod restart; readiness waits for the model; direct unauthorized access fails. |
| 4. Gateway governance | Add Portkey and two distinct sample application identities. | Route requests and demonstrate independent usage counters and limit enforcement. |
| 5. Managed comparison | Add an approved managed Azure model route and run the same synthetic workload. | Compare cost, quality, latency, throughput, and operational responsibilities. |
| 6. Optimization | Vary context size and concurrency; explore supported quantization, batching, and cache behavior. | Measurements show the effects and explain a hosting recommendation. |

Training, fine-tuning, multi-region HA, production rollout, a vector database,
and advanced intent routing are outside the initial lab.

## 7. Acceptance Criteria

- A documented deployment produces a working chat response through
  backend -> Portkey -> vLLM on AKS.
- A second route produces a response from the selected managed endpoint.
- Application A exhausting its configured limit does not exhaust application
  B's independent allowance. Test RPM, TPM, and period quotas separately.
- Limit violations return documented error statuses; test window resets,
  concurrent requests, and streaming-token accounting. Record any enforcement
  overshoot rather than claiming an exact hard cap without evidence.
- Invalid credentials and attempts to bypass the gateway are rejected.
- A restarted serving pod reloads its model and only receives traffic when ready.
- A repeatable benchmark records model/version, hardware, input/output lengths,
  concurrency, request count, p50/p95 latency, time to first token, throughput,
  failures, and output quality against predefined sample tasks.
- Before benchmarking, agree workload size, acceptable quality, latency,
  throughput, and budget targets. These are currently TBD, not assumed.
- A cost report distinguishes measured token usage, estimated API charges,
  and actual allocated infrastructure cost, including idle time.
- Cleanup removes the lab's billable resources and verifies their removal.

## 8. Decisions to Confirm Before Provisioning

- Azure region, available CPU/GPU quota, and total lab budget.
- CPU-first learning versus access to a GPU for the serving lab.
- Model ID, license constraints, precision, context length, and quality expectations.
- Number of applications, concurrent users, and expected traffic.
- Per-app RPM, TPM, period quota, and whether a separate monetary budget is required.
- Portkey hosting mode, feature availability, licensing, and approved data path.
- Whether APIM provides a required capability beyond Portkey.
- The intended meaning of "LLM DB" and "tiny" in the colleague's notes.

## 9. Official References

- [vLLM online serving and API compatibility](https://docs.vllm.ai/en/stable/serving/online_serving/)
- [Hugging Face model hub](https://huggingface.co/docs/hub/models)
- [Portkey gateway capabilities](https://portkey.ai/docs/product/ai-gateway)
- [Azure APIM LLM token limits](https://learn.microsoft.com/en-us/azure/api-management/llm-token-limit-policy)
- [AKS GPU node pools](https://learn.microsoft.com/en-us/azure/aks/use-nvidia-gpu)
- [Azure OpenAI pricing: an example of managed-model billing](https://azure.microsoft.com/en-us/pricing/details/azure-openai/)

Check current model availability, regional capacity, product editions, and pricing
when implementing the lab.