import json
import logging
import os
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

import psycopg2


LOGGER = logging.getLogger("s4-mcp")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
EMBED_URL = os.environ.get("EMBED_URL", "http://tei-embed:8000/v1/embeddings")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
NAMESPACE = os.environ.get("POD_NAMESPACE", "ai-lab")

SAMPLE_DOCS = [
    {
        "source": "istio-zero-trust.md",
        "text": (
            "Scenario 4 enables the AKS Istio service mesh add-on with PeerAuthentication STRICT mTLS. "
            "Istio Ingress Gateway routes HTTPS traffic to the Planner Agent, Grafana, Jaeger, and LiteLLM UI. "
            "AuthorizationPolicy and NetworkPolicy block agents from calling vLLM or MCP directly."
        ),
    },
    {
        "source": "pgvector-open-weight.md",
        "text": (
            "Scenario 4 runs 100 percent in-cluster using open-weight models on CPU vLLM: "
            "Qwen2.5-0.5B-Instruct for capable tasks, SmolLM2-360M-Instruct for fast tasks, and "
            "BAAI/bge-small-en-v1.5 (384 dimensions) stored in PostgreSQL 16 with pgvector HNSW."
        ),
    },
    {
        "source": "governance-guardrails.md",
        "text": (
            "LiteLLM enforces Team A ($20/30d) and Team B ($5/30d) budgets, tag-based routing "
            "(fast-only and capable-only), pre-call PII redaction and prompt-injection blocking, "
            "and emits OpenTelemetry traces to OTel Collector and Jaeger plus compliance audit logs."
        ),
    },
]


def get_db():
    return psycopg2.connect(DATABASE_URL)


def ensure_schema():
    if not DATABASE_URL:
        return
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS rag_chunks (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                chunk_index INT NOT NULL,
                content TEXT NOT NULL,
                embedding vector(384) NOT NULL
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ai_audit_logs (
                id SERIAL PRIMARY KEY,
                created_at TIMESTAMPTZ DEFAULT now(),
                trace_id TEXT,
                team_id TEXT,
                key_alias TEXT,
                tags TEXT,
                model_selected TEXT,
                guardrail_verdict TEXT,
                mcp_tools_used TEXT,
                total_tokens INT DEFAULT 0,
                status TEXT
            );
        """)
        conn.commit()


def embed_text(text):
    req = Request(
        EMBED_URL,
        data=json.dumps({"model": EMBED_MODEL, "input": text}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=30) as resp:
        res = json.load(resp)
    return res["data"][0]["embedding"]


def tool_pgvector_rag_search(query, top_k=3):
    vec = embed_text(query)
    vec_lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT source, content, 1 - (embedding <=> %s::vector) AS similarity "
            "FROM rag_chunks ORDER BY embedding <=> %s::vector LIMIT %s;",
            (vec_lit, vec_lit, int(top_k)),
        )
        rows = cur.fetchall()
    return [
        {"source": r[0], "text": r[1], "similarity": round(float(r[2]), 4)}
        for r in rows
    ]


def tool_cluster_health_summary():
    token_path = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
    ca_path = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    if not token_path.exists():
        return {"namespace": NAMESPACE, "pods": [], "note": "outside-cluster"}
    token = token_path.read_text(encoding="utf-8").strip()
    ctx = ssl.create_default_context(cafile=str(ca_path))
    req = Request(
        f"https://kubernetes.default.svc/api/v1/namespaces/{NAMESPACE}/pods",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urlopen(req, context=ctx, timeout=10) as resp:
        data = json.load(resp)
    pods = []
    for p in data.get("items", []):
        statuses = p.get("status", {}).get("containerStatuses") or []
        ready = all(cs.get("ready") for cs in statuses) if statuses else False
        pods.append({
            "name": p["metadata"]["name"],
            "phase": p.get("status", {}).get("phase"),
            "ready": ready,
        })
    return {"namespace": NAMESPACE, "total_pods": len(pods), "ready_pods": sum(1 for x in pods if x["ready"]), "pods": pods}


def tool_spend_summary():
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            'SELECT COALESCE(key_alias, \'unnamed\'), COALESCE(max_budget, 0), '
            'COALESCE(spend, 0), COALESCE(rpm_limit, 0) '
            'FROM "LiteLLM_VerificationToken" ORDER BY key_alias;'
        )
        rows = cur.fetchall()
    return {
        "keys": [
            {"key_alias": r[0], "max_budget_usd": float(r[1]), "spend_usd": round(float(r[2]), 6), "rpm_limit": int(r[3])}
            for r in rows
        ]
    }


TOOLS_META = [
    {"name": "pgvector_rag_search", "description": "Search pgvector RAG chunks for grounded answers"},
    {"name": "cluster_health_summary", "description": "Return sanitized Pod readiness in ai-lab"},
    {"name": "spend_summary", "description": "Query PostgreSQL per-team/key spend and budget"},
]


class Handler(BaseHTTPRequestHandler):
    def respond_json(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.respond_json(200, {"status": "ok", "service": "mcp-infra-tools", "tools": len(TOOLS_META)})
            return
        if self.path == "/mcp/tools":
            self.respond_json(200, {"tools": TOOLS_META})
            return
        self.respond_json(404, {"error": "Not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")

        if self.path == "/ingest":
            docs = body.get("documents") or SAMPLE_DOCS
            stored = 0
            with get_db() as conn, conn.cursor() as cur:
                for doc in docs:
                    src = str(doc.get("source", "doc.md"))[:120]
                    txt = str(doc.get("text", "")).strip()
                    if not txt:
                        continue
                    vec = embed_text(txt)
                    vec_lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                    cur.execute(
                        "INSERT INTO rag_chunks (source, chunk_index, content, embedding) VALUES (%s, %s, %s, %s::vector);",
                        (src, 0, txt, vec_lit),
                    )
                    stored += 1
                conn.commit()
            self.respond_json(200, {"status": "ok", "chunks_stored": stored})
            return

        if self.path == "/audit":
            with get_db() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO ai_audit_logs (trace_id, team_id, key_alias, tags, model_selected, guardrail_verdict, mcp_tools_used, total_tokens, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);",
                    (
                        body.get("trace_id", ""),
                        body.get("team_id", ""),
                        body.get("key_alias", ""),
                        ",".join(body.get("tags") or []),
                        body.get("model_selected", ""),
                        body.get("guardrail_verdict", "ok"),
                        ",".join(body.get("mcp_tools_used") or []),
                        int(body.get("total_tokens", 0)),
                        body.get("status", "ok"),
                    ),
                )
                conn.commit()
            self.respond_json(200, {"status": "recorded"})
            return

        if self.path == "/mcp":
            method = body.get("method", "")
            params = body.get("params") or {}
            req_id = body.get("id", 1)
            if method == "tools/list":
                self.respond_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_META}})
                return
            if method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                t0 = time.monotonic()
                if name == "pgvector_rag_search":
                    res = tool_pgvector_rag_search(args.get("query", ""), args.get("top_k", 3))
                elif name == "cluster_health_summary":
                    res = tool_cluster_health_summary()
                elif name == "spend_summary":
                    res = tool_spend_summary()
                else:
                    self.respond_json(404, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
                    return
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                self.respond_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tool": name, "duration_ms": elapsed_ms, "data": res}})
                return

        self.respond_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        LOGGER.info(fmt, *args)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for attempt in range(15):
        try:
            ensure_schema()
            break
        except Exception as exc:
            LOGGER.warning("Waiting for postgres (%s): %s", attempt + 1, exc)
            time.sleep(2)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
