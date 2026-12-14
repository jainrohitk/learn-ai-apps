import json
import logging
import os
import socket
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LOGGER = logging.getLogger("ai-lab-s3")
MAX_BODY_BYTES = 32768
INDEX_HTML = Path(__file__).with_name("index.html").read_bytes()

# Static prefix intentionally >= 1,024 tokens so Azure OpenAI prefix prompt caching activates.
STATIC_SYSTEM_PREFIX = (
    "You are an Azure AI infrastructure assistant operating inside a private AKS cluster. "
    "Follow these strict context-engineering and grounding rules:\n"
    "1. Answer ONLY using the retrieved RAG context and the user's question. "
    "If the retrieved context does not contain the answer, state clearly what is missing.\n"
    "2. Cite every factual claim using the source identifier in square brackets, e.g. [aks-networking.md].\n"
    "3. Never fabricate endpoints, credentials, resource names, or metrics.\n"
    "4. Keep answers concise, structured, and operationally accurate.\n\n"
    "=== SHARED PLATFORM REFERENCE (STATIC PREFIX FOR PROMPT CACHING) ===\n"
    + "\n".join(
        f"- Reference Rule {i:02d}: All AKS-to-Foundry and AKS-to-Cosmos DB data traffic traverses "
        f"Private Endpoints inside VNet 10.20.0.0/16 with publicNetworkAccess disabled. "
        f"LiteLLM enforces per-app virtual keys, RPM/TPM limits, and spend budgets backed by PostgreSQL. "
        f"Authentication uses AKS Workload Identity and Microsoft Entra ID RBAC without API keys. "
        f"Context engineering places static instructions first and dynamic RAG chunks last to maximize "
        f"provider prompt-cache hits (cached_tokens) and minimize Time-to-First-Token."
        for i in range(1, 22)
    )
)

SAMPLE_DOCS = [
    {
        "source": "aks-private-networking.md",
        "text": (
            "Scenario 3 places AKS nodes in subnet snet-aks and Azure Private Endpoints in snet-pe "
            "within VNet 10.20.0.0/16. Private DNS zones privatelink.openai.azure.com and "
            "privatelink.documents.azure.com resolve Foundry and Cosmos DB to 10.20.x.x private IPs. "
            "Both services set publicNetworkAccess to Disabled. NetworkPolicy blocks app pods from "
            "connecting directly to Foundry so all LLM traffic must flow through LiteLLM on port 4000."
        ),
    },
    {
        "source": "litellm-governance.md",
        "text": (
            "LiteLLM runs in stateful mode backed by an in-cluster PostgreSQL database. "
            "Each calling app receives a separate virtual key with independent RPM, TPM, and spend budgets. "
            "App A has a strict burst limit to demonstrate 429 isolation while App B continues operating. "
            "LiteLLM authenticates to Microsoft AI Foundry using AKS Workload Identity with the "
            "Cognitive Services OpenAI User RBAC role instead of static API keys."
        ),
    },
    {
        "source": "cosmos-rag-caching.md",
        "text": (
            "Document chunks are embedded using text-embedding-3-small through LiteLLM and stored in "
            "Azure Cosmos DB for NoSQL (Serverless) with a DiskANN vector index on /embedding. "
            "App pods authenticate to Cosmos DB using Workload Identity and Cosmos DB Built-in Data Contributor. "
            "To maximize Azure OpenAI prompt caching (cached_tokens), static system rules and reference "
            "guides are placed at the start of the prompt (>= 1024 tokens) and dynamic RAG chunks at the end."
        ),
    },
]


def chunk_text(text, max_chars=500, overlap=80):
    text = " ".join(text.split())
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = max(0, end - overlap)
    return chunks


def compact_history(history, max_turns=4, max_chars_per_turn=300):
    if not isinstance(history, list):
        return []
    compacted = []
    for item in history[-max_turns:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            compacted.append({"role": role, "content": content.strip()[:max_chars_per_turn]})
    return compacted


def build_context_messages(prompt, chunks, history=None, max_rag_chars=2400):
    # Prefix-first ordering: static system prefix -> RAG context -> compacted history -> user prompt.
    messages = [{"role": "system", "content": STATIC_SYSTEM_PREFIX}]

    rag_lines = []
    used = 0
    citations = []
    for ch in chunks or []:
        src = str(ch.get("source", "unknown"))
        txt = str(ch.get("text", "")).strip()
        if not txt:
            continue
        entry = f"[{src}] {txt}"
        if used + len(entry) > max_rag_chars:
            break
        rag_lines.append(entry)
        used += len(entry)
        if src not in citations:
            citations.append(src)

    if rag_lines:
        messages.append({
            "role": "system",
            "content": "=== RETRIEVED RAG CONTEXT ===\n" + "\n".join(rag_lines),
        })

    messages.extend(compact_history(history))
    messages.append({"role": "user", "content": prompt})
    return messages, citations


class CosmosVectorStore:
    def __init__(self, endpoint, database_name="ragdb", container_name="chunks"):
        from azure.cosmos import CosmosClient
        from azure.identity import DefaultAzureCredential

        credential = DefaultAzureCredential()
        self.client = CosmosClient(endpoint, credential=credential)
        self.container = self.client.get_database_client(database_name).get_container_client(container_name)

    def upsert_chunk(self, source, chunk_index, text, embedding):
        item_id = f"{source}-{chunk_index}-{uuid.uuid4().hex[:8]}"
        self.container.upsert_item({
            "id": item_id,
            "source": source,
            "chunk_index": chunk_index,
            "text": text,
            "embedding": embedding,
        })
        return item_id

    def search(self, query_embedding, top_k=3):
        query = (
            "SELECT TOP @top_k c.source, c.text, VectorDistance(c.embedding, @vec) AS score "
            "FROM c ORDER BY VectorDistance(c.embedding, @vec)"
        )
        items = list(self.container.query_items(
            query=query,
            parameters=[
                {"name": "@top_k", "value": top_k},
                {"name": "@vec", "value": query_embedding},
            ],
            enable_cross_partition_query=True,
        ))
        return items


class Handler(BaseHTTPRequestHandler):
    def respond_json(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_json_body(self):
        if self.headers.get_content_type() != "application/json":
            self.respond_json(415, {"error": "Use Content-Type: application/json"})
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.respond_json(400, {"error": "Invalid Content-Length"})
            return None
        if not 0 < length <= MAX_BODY_BYTES:
            self.respond_json(413, {"error": f"Body must contain 1 to {MAX_BODY_BYTES} bytes"})
            return None
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            self.respond_json(400, {"error": "Body must be valid JSON"})
            return None
        if not isinstance(body, dict):
            self.respond_json(400, {"error": "Body must be a JSON object"})
            return None
        return body

    def gateway_headers(self, request_id):
        headers = {"Content-Type": "application/json", "x-request-id": request_id}
        if self.server.gateway_api_key:
            headers["Authorization"] = f"Bearer {self.server.gateway_api_key}"
        return headers

    def embed_text(self, text, request_id):
        payload = {"model": self.server.embed_alias, "input": text}
        req = Request(
            self.server.gateway_url + "/embeddings",
            data=json.dumps(payload).encode("utf-8"),
            headers=self.gateway_headers(request_id),
            method="POST",
        )
        with urlopen(req, timeout=30) as resp:
            res = json.load(resp)
        return res["data"][0]["embedding"]

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(INDEX_HTML)))
            self.end_headers()
            self.wfile.write(INDEX_HTML)
            return
        if self.path == "/health":
            self.respond_json(200, {
                "status": "ok",
                "app": self.server.app_name,
                "rag_configured": self.server.vector_store is not None,
            })
            return
        self.respond_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/ingest":
            self.handle_ingest()
            return
        if self.path == "/ask":
            self.handle_ask()
            return
        self.respond_json(404, {"error": "Not found"})

    def handle_ingest(self):
        body = self.read_json_body()
        if body is None:
            return
        if self.server.vector_store is None:
            self.respond_json(503, {"error": "Cosmos DB vector store is not configured"})
            return
        docs = body.get("documents") or SAMPLE_DOCS
        if not isinstance(docs, list) or not docs:
            self.respond_json(400, {"error": "documents must be a non-empty list"})
            return

        request_id = str(uuid.uuid4())
        stored = 0
        try:
            for doc in docs:
                source = str(doc.get("source", "doc.txt"))[:120]
                text = str(doc.get("text", ""))
                for idx, chunk in enumerate(chunk_text(text)):
                    emb = self.embed_text(chunk, request_id)
                    self.server.vector_store.upsert_chunk(source, idx, chunk, emb)
                    stored += 1
        except HTTPError as err:
            code = err.code
            err.close()
            self.respond_json(code if code == 429 else 502, {
                "error": "Gateway rejected embedding request",
                "upstream_status": code,
                "request_id": request_id,
            })
            return
        except Exception as err:
            LOGGER.error("ingest_failed request_id=%s err=%s", request_id, type(err).__name__)
            self.respond_json(502, {"error": "Ingestion failed", "request_id": request_id})
            return

        self.respond_json(200, {"status": "ok", "chunks_stored": stored, "request_id": request_id})

    def handle_ask(self):
        body = self.read_json_body()
        if body is None:
            return
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
            self.respond_json(400, {"error": "prompt must contain 1 to 2000 characters"})
            return

        use_rag = bool(body.get("use_rag", True)) and (self.server.vector_store is not None)
        stream = bool(body.get("stream", False))
        history = body.get("history", [])
        request_id = str(uuid.uuid4())
        chunks = []

        try:
            if use_rag:
                query_emb = self.embed_text(prompt, request_id)
                chunks = self.server.vector_store.search(query_emb, top_k=3)

            messages, citations = build_context_messages(prompt, chunks, history=history)
            payload = {
                "model": self.server.model_alias,
                "messages": messages,
                "max_tokens": 350,
                "stream": stream,
            }
            if stream:
                payload["stream_options"] = {"include_usage": True}

            req = Request(
                self.server.gateway_url + "/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=self.gateway_headers(request_id),
                method="POST",
            )

            started = time.monotonic()
            if not stream:
                with urlopen(req, timeout=90) as resp:
                    result = json.load(resp)
                ttft_ms = int((time.monotonic() - started) * 1000)
                answer = result["choices"][0]["message"]["content"]
                model = result.get("model", self.server.model_alias)
                usage = result.get("usage") or {}
                cached_tokens = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                LOGGER.info(
                    "app=%s request_id=%s model=%s cached_tokens=%s status=200",
                    self.server.app_name, request_id, model, cached_tokens,
                )
                self.respond_json(200, {
                    "app": self.server.app_name,
                    "requested_alias": self.server.model_alias,
                    "model": model,
                    "answer": answer,
                    "citations": citations,
                    "usage": usage,
                    "cached_tokens": cached_tokens,
                    "ttft_ms": ttft_ms,
                    "request_id": request_id,
                })
                return

            # Streaming SSE mode
            with urlopen(req, timeout=90) as resp:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                ttft_ms = None
                model = self.server.model_alias
                usage = {}
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk_obj = json.loads(data_str)
                    except ValueError:
                        continue
                    if chunk_obj.get("model"):
                        model = chunk_obj["model"]
                    if chunk_obj.get("usage"):
                        usage = chunk_obj["usage"]
                    choices = chunk_obj.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        if delta:
                            if ttft_ms is None:
                                ttft_ms = int((time.monotonic() - started) * 1000)
                            sse_evt = json.dumps({"type": "token", "content": delta})
                            self.wfile.write(f"data: {sse_evt}\n\n".encode("utf-8"))
                            self.wfile.flush()

                cached_tokens = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                done_evt = json.dumps({
                    "type": "done",
                    "app": self.server.app_name,
                    "requested_alias": self.server.model_alias,
                    "model": model,
                    "citations": citations,
                    "usage": usage,
                    "cached_tokens": cached_tokens,
                    "ttft_ms": ttft_ms,
                    "request_id": request_id,
                })
                self.wfile.write(f"data: {done_evt}\n\n".encode("utf-8"))
                self.wfile.flush()
                LOGGER.info(
                    "app=%s request_id=%s model=%s cached_tokens=%s stream=true status=200",
                    self.server.app_name, request_id, model, cached_tokens,
                )
        except HTTPError as error:
            upstream_status = error.code
            error.close()
            status_out = 429 if upstream_status == 429 else 502
            LOGGER.error(
                "app=%s request_id=%s upstream_status=%s",
                self.server.app_name, request_id, upstream_status,
            )
            self.respond_json(status_out, {
                "error": "Rate limit exceeded on gateway" if status_out == 429 else "Gateway or model rejected the request",
                "upstream_status": upstream_status,
                "request_id": request_id,
            })
        except (TimeoutError, socket.timeout):
            self.respond_json(504, {"error": "AI request timed out", "request_id": request_id})
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                self.respond_json(504, {"error": "AI request timed out", "request_id": request_id})
                return
            self.respond_json(503, {"error": "Gateway unreachable", "request_id": request_id})
        except (ValueError, KeyError, IndexError, TypeError):
            self.respond_json(502, {"error": "Invalid AI response", "request_id": request_id})

    def log_message(self, format_string, *args):
        LOGGER.info("%s %s", self.server.app_name, format_string % args)


def create_server(
    address,
    gateway_url,
    gateway_api_key,
    model_alias="auto",
    embed_alias="embed",
    app_name="rag-app",
    vector_store=None,
):
    server = ThreadingHTTPServer(address, Handler)
    server.app_name = app_name
    server.gateway_url = gateway_url.rstrip("/")
    server.gateway_api_key = gateway_api_key
    server.model_alias = model_alias
    server.embed_alias = embed_alias
    server.vector_store = vector_store
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cosmos_endpoint = os.environ.get("COSMOS_ENDPOINT", "").strip()
    store = None
    if cosmos_endpoint:
        store = CosmosVectorStore(
            cosmos_endpoint,
            os.environ.get("COSMOS_DATABASE", "ragdb"),
            os.environ.get("COSMOS_CONTAINER", "chunks"),
        )
    create_server(
        ("0.0.0.0", 8080),
        os.environ["GATEWAY_URL"],
        os.environ.get("GATEWAY_API_KEY", ""),
        os.environ.get("MODEL_ALIAS", "auto"),
        os.environ.get("EMBED_ALIAS", "embed"),
        os.environ.get("APP_NAME", "rag-app"),
        vector_store=store,
    ).serve_forever()
