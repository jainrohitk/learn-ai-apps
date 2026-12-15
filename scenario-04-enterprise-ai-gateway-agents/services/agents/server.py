import json
import logging
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


LOGGER = logging.getLogger("s4-agents")
AGENT_ROLE = os.environ.get("AGENT_ROLE", "planner")
TEAM_ID = os.environ.get("TEAM_ID", "team-platform" if AGENT_ROLE == "planner" else "team-research")
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://litellm:4000/v1").rstrip("/")
GATEWAY_API_KEY = os.environ.get("GATEWAY_API_KEY", "")
GUARDRAIL_URL = os.environ.get("GUARDRAIL_URL", "http://guardrail:8080").rstrip("/")
MCP_URL = os.environ.get("MCP_URL", "http://mcp-server:8080").rstrip("/")
SPECIALIST_URL = os.environ.get("SPECIALIST_URL", "http://specialist-agent:8080").rstrip("/")
OTLP_ENDPOINT = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://otel-collector:4318/v1/traces")
INDEX_HTML = Path(__file__).with_name("index.html").read_bytes()

METRICS_LOCK = threading.Lock()
AGENT_METRICS = {"tasks_total": 0, "a2a_calls_total": 0, "mcp_calls_total": 0, "guardrail_blocks_total": 0}


def init_tracer():
    provider = TracerProvider(resource=Resource.create({"service.name": f"{AGENT_ROLE}-agent"}))
    if OTLP_ENDPOINT:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=OTLP_ENDPOINT)))
    trace.set_tracer_provider(provider)
    return trace.get_tracer(__name__)


TRACER = init_tracer()


def http_json(url, payload=None, headers=None, timeout=90):
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    inject(hdrs)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(url, data=data, headers=hdrs, method="POST" if payload is not None else "GET")
    with urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def call_guardrail(stage, text):
    with TRACER.start_as_current_span(f"guardrail.{stage}") as span:
        try:
            res = http_json(f"{GUARDRAIL_URL}/guardrail/{stage}", {"text": text}, timeout=10)
            span.set_attribute("guardrail.allowed", True)
            span.set_attribute("guardrail.redactions", res.get("redactions", 0))
            return res
        except HTTPError as err:
            body = json.loads(err.read().decode("utf-8") or "{}")
            err.close()
            span.set_attribute("guardrail.allowed", False)
            span.set_attribute("guardrail.reason", body.get("reason", "blocked"))
            with METRICS_LOCK:
                AGENT_METRICS["guardrail_blocks_total"] += 1
            return body


def call_mcp_tool(tool_name, arguments=None):
    with TRACER.start_as_current_span(f"mcp.tool.{tool_name}") as span:
        with METRICS_LOCK:
            AGENT_METRICS["mcp_calls_total"] += 1
        res = http_json(
            f"{MCP_URL}/mcp",
            {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "tools/call", "params": {"name": tool_name, "arguments": arguments or {}}},
            timeout=30,
        )
        result = res.get("result", {})
        span.set_attribute("mcp.duration_ms", result.get("duration_ms", 0))
        return result


def call_litellm_chat(messages, tags=None, model=None, max_tokens=220):
    with TRACER.start_as_current_span("litellm.chat_completions") as span:
        headers = {}
        if GATEWAY_API_KEY:
            headers["Authorization"] = f"Bearer {GATEWAY_API_KEY}"
        chosen_model = model or ("routed" if tags else "auto")
        payload = {
            "model": chosen_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": False,
        }
        if tags:
            payload["tags"] = tags
            span.set_attribute("litellm.tags", ",".join(tags))
        res = http_json(f"{GATEWAY_URL}/chat/completions", payload, headers=headers, timeout=120)
        span.set_attribute("litellm.model", res.get("model", ""))
        return res


def record_audit(trace_id, tags, model_selected, verdict, mcp_tools, total_tokens, status):
    try:
        http_json(
            f"{MCP_URL}/audit",
            {
                "trace_id": trace_id,
                "team_id": TEAM_ID,
                "key_alias": f"{AGENT_ROLE}-agent",
                "tags": tags or [],
                "model_selected": model_selected,
                "guardrail_verdict": verdict,
                "mcp_tools_used": mcp_tools,
                "total_tokens": total_tokens,
                "status": status,
            },
            timeout=5,
        )
    except Exception:
        pass


def handle_specialist_task(prompt, tags):
    with TRACER.start_as_current_span("a2a.specialist.execute") as span:
        span.set_attribute("agent.role", "specialist")
        rag = call_mcp_tool("pgvector_rag_search", {"query": prompt, "top_k": 3})
        chunks = rag.get("data") or []
        citations = []
        ctx_lines = []
        for c in chunks:
            src = c.get("source", "doc")
            if src not in citations:
                citations.append(src)
            ctx_lines.append(f"[{src}] {c.get('text', '')}")

        sys_msg = (
            "You are the Specialist RAG Agent. Answer concisely using ONLY the retrieved context below. "
            "Cite sources in square brackets like [source.md].\n\n"
            + ("\n".join(ctx_lines) if ctx_lines else "No RAG documents ingested yet.")
        )
        llm_res = call_litellm_chat(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
            tags=tags,
        )
        answer = llm_res["choices"][0]["message"]["content"]
        usage = llm_res.get("usage") or {}
        return {
            "answer": answer,
            "model": llm_res.get("model", ""),
            "citations": citations,
            "usage": usage,
            "mcp_tools": ["pgvector_rag_search"],
        }


def handle_planner_ask(prompt, tags, use_a2a=True):
    trace_ctx = trace.get_current_span().get_span_context()
    trace_id = format(trace_ctx.trace_id, "032x") if trace_ctx.is_valid else str(uuid.uuid4())
    t0 = time.monotonic()

    pre = call_guardrail("pre", prompt)
    if not pre.get("allowed", False):
        record_audit(trace_id, tags, "", pre.get("reason", "blocked"), [], 0, "blocked")
        return 400, {"error": "Blocked by pre-call guardrail", "reason": pre.get("reason"), "trace_id": trace_id}

    clean_prompt = pre.get("text", prompt)
    mcp_tools_used = []
    extra_context = []

    lower = clean_prompt.lower()
    if any(k in lower for k in ("health", "pod", "cluster", "status")):
        h = call_mcp_tool("cluster_health_summary")
        mcp_tools_used.append("cluster_health_summary")
        d = h.get("data") or {}
        extra_context.append(f"Cluster health: {d.get('ready_pods', 0)}/{d.get('total_pods', 0)} pods ready.")

    if any(k in lower for k in ("spend", "budget", "cost")):
        s = call_mcp_tool("spend_summary")
        mcp_tools_used.append("spend_summary")
        extra_context.append("Spend summary: " + json.dumps(s.get("data") or {}))

    if use_a2a:
        with TRACER.start_as_current_span("a2a.delegate_to_specialist"):
            with METRICS_LOCK:
                AGENT_METRICS["a2a_calls_total"] += 1
            spec_res = http_json(
                f"{SPECIALIST_URL}/a2a/tasks",
                {"prompt": clean_prompt, "tags": tags},
                timeout=120,
            )
            answer = spec_res["answer"]
            model = spec_res["model"]
            citations = spec_res.get("citations", [])
            usage = spec_res.get("usage", {})
            mcp_tools_used.extend(spec_res.get("mcp_tools", []))
    else:
        sys_msg = "You are the Planner Agent. Answer concisely."
        if extra_context:
            sys_msg += "\n" + "\n".join(extra_context)
        llm_res = call_litellm_chat(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": clean_prompt}],
            tags=tags,
        )
        answer = llm_res["choices"][0]["message"]["content"]
        model = llm_res.get("model", "")
        citations = []
        usage = llm_res.get("usage") or {}

    if extra_context and use_a2a:
        answer = answer + "\n\n[MCP Diagnostics]\n" + "\n".join(extra_context)

    post = call_guardrail("post", answer)
    if not post.get("allowed", False):
        record_audit(trace_id, tags, model, post.get("reason", "blocked"), mcp_tools_used, usage.get("total_tokens", 0), "blocked_post")
        return 400, {"error": "Blocked by post-call guardrail", "reason": post.get("reason"), "trace_id": trace_id}

    verdict = f"ok(redactions={pre.get('redactions', 0)})"
    record_audit(trace_id, tags, model, verdict, mcp_tools_used, usage.get("total_tokens", 0), "ok")
    return 200, {
        "agent": AGENT_ROLE,
        "team_id": TEAM_ID,
        "model": model,
        "tags": tags,
        "answer": post.get("text", answer),
        "citations": citations,
        "mcp_tools_used": mcp_tools_used,
        "a2a_delegated": use_a2a,
        "pii_redactions": pre.get("redactions", 0),
        "usage": usage,
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "trace_id": trace_id,
    }


class Handler(BaseHTTPRequestHandler):
    def respond_json(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/" and AGENT_ROLE == "planner":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(INDEX_HTML)))
            self.end_headers()
            self.wfile.write(INDEX_HTML)
            return
        if self.path == "/health":
            self.respond_json(200, {"status": "ok", "agent": AGENT_ROLE, "team": TEAM_ID})
            return
        if self.path == "/.well-known/agent.json":
            self.respond_json(200, {
                "name": f"{AGENT_ROLE}-agent",
                "team_id": TEAM_ID,
                "protocol": "a2a/1.0",
                "skills": ["rag-diagnostics", "cluster-health"] if AGENT_ROLE == "specialist" else ["triage", "a2a-delegation"],
            })
            return
        if self.path == "/metrics":
            with METRICS_LOCK:
                lines = [
                    f"agent_tasks_total{{role=\"{AGENT_ROLE}\"}} {AGENT_METRICS['tasks_total']}",
                    f"agent_a2a_calls_total{{role=\"{AGENT_ROLE}\"}} {AGENT_METRICS['a2a_calls_total']}",
                    f"agent_mcp_calls_total{{role=\"{AGENT_ROLE}\"}} {AGENT_METRICS['mcp_calls_total']}",
                    f"agent_guardrail_blocks_total{{role=\"{AGENT_ROLE}\"}} {AGENT_METRICS['guardrail_blocks_total']}",
                ]
            payload = ("\n".join(lines) + "\n").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.respond_json(404, {"error": "Not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        ctx = extract(dict(self.headers))

        with METRICS_LOCK:
            AGENT_METRICS["tasks_total"] += 1

        if self.path == "/ingest" and AGENT_ROLE == "planner":
            with TRACER.start_as_current_span("planner.ingest", context=ctx):
                res = http_json(f"{MCP_URL}/ingest", body, timeout=60)
                self.respond_json(200, res)
            return

        if self.path == "/a2a/tasks" and AGENT_ROLE == "specialist":
            with TRACER.start_as_current_span("specialist.a2a_task", context=ctx):
                try:
                    res = handle_specialist_task(str(body.get("prompt", "")), body.get("tags") or [])
                    self.respond_json(200, res)
                except HTTPError as err:
                    code = err.code
                    err.close()
                    self.respond_json(429 if code == 429 else 502, {"error": "Upstream gateway error", "upstream_status": code})
            return

        if self.path == "/ask" and AGENT_ROLE == "planner":
            prompt = body.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
                self.respond_json(400, {"error": "prompt must contain 1 to 2000 characters"})
                return
            tags = body.get("tags") or []
            use_a2a = bool(body.get("use_a2a", True))
            with TRACER.start_as_current_span("planner.ask", context=ctx):
                try:
                    status, payload = handle_planner_ask(prompt, tags, use_a2a=use_a2a)
                    self.respond_json(status, payload)
                except HTTPError as err:
                    code = err.code
                    err.close()
                    self.respond_json(429 if code == 429 else 502, {"error": "Gateway rejected request", "upstream_status": code})
                except URLError:
                    self.respond_json(503, {"error": "Downstream service unreachable"})
            return

        self.respond_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        LOGGER.info("%s %s", AGENT_ROLE, fmt % args)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
