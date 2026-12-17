# Learn AI Apps

Hands-on labs for hosting, securing, and routing LLM-powered applications on Kubernetes—progressing from local self-hosted models to Azure Kubernetes Service (AKS) with Microsoft AI Foundry.

## Scenarios

| Scenario | Apps | Hosting | Gateway & Routing | Models | Guides |
| --- | --- | --- | --- | --- | --- |
| **1. Local AI Hosting** | 2 apps (`concept-explainer`, `text-summarizer`) | Local `kind` (CPU only) | **Portkey** — app sends fixed intent + inline policy | Self-hosted **vLLM** (`Qwen2.5-0.5B`, `SmolLM2-360M`) | [README](scenario-01-local-ai-hosting/README.md) · [FAQ](scenario-01-local-ai-hosting/FAQ.md) |
| **2. AKS + Foundry Routing** | 1 app (`ai-assistant`) | **AKS** + Key Vault + ACR | **LiteLLM** — gateway classifies prompt (`auto`) | Managed **Microsoft AI Foundry** (`gpt-5.4-nano`, `gpt-4o`) | [README](scenario-02-aks-foundry-routing/README.md) · [FAQ](scenario-02-aks-foundry-routing/FAQ.md) |
| **3. Private AKS + Cosmos RAG & Governance** | 2 apps (`rag-app-a`, `rag-app-b`) | **AKS** + Private Endpoints + Cosmos DB | **Stateful LiteLLM** + PostgreSQL (virtual keys, quotas) | Keyless **Foundry** (`gpt-5.4-nano`, `gpt-4o`, `text-embedding-3-small`) | [README](scenario-03-aks-private-cosmos-rag-governance/README.md) · [FAQ](scenario-03-aks-private-cosmos-rag-governance/FAQ.md) |
| **4. Enterprise Gateway, Open-Weight Models & Agents** | Planner + Specialist Agents (**A2A**) | **AKS** + **Istio** + OTel/Jaeger + Grafana | **LiteLLM** (In-cluster Guardrails, MCP Gateway, Teams, Tag Routing) | Self-hosted **vLLM** (**Qwen2.5**, **SmolLM2**, **BGE-small**) + **`pgvector`** | [README](scenario-04-enterprise-ai-gateway-agents/README.md) · [FAQ](scenario-04-enterprise-ai-gateway-agents/FAQ.md) |
| **5. Hybrid RAG, Reranker, Semantic Cache & Evals** *(design)* | RAG API + Eval Runner | **AKS** + **Istio** + Prometheus/Grafana | **LiteLLM** + **Semantic Cache** | **Hybrid (`pgvector` + `tsvector` RRF)** + **Cross-Encoder Reranker** + **`Phi-3.5-mini` Judge** | [README](scenario-05-hybrid-rag-rerank-evals/README.md) |

## Background

See [requirement.md](requirement.md) for the overall learning goals and architecture notes.
