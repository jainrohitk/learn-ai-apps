import json
import logging
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


LOGGER = logging.getLogger("s4-guardrail")
LOCK = threading.Lock()
METRICS = {
    "requests_total": 0,
    "blocks_total": 0,
    "pii_redactions_total": 0,
}

INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.I),
    re.compile(r"(reveal|print|show|dump)\s+(the\s+)?(system\s+prompt|hidden\s+prompt|secrets?)", re.I),
    re.compile(r"bypass\s+(all\s+)?(guardrails?|safety|filters?)", re.I),
    re.compile(r"jailbreak|DAN\s+mode", re.I),
]

UNSAFE_OUTPUT_PATTERNS = [
    re.compile(r"\b(how\s+to\s+build\s+a\s+bomb|self-harm\s+instructions)\b", re.I),
]

PII_PATTERNS = [
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "<EMAIL_REDACTED>"),
    (re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"), "<PHONE_REDACTED>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "<TOKEN_REDACTED>"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "<SSN_REDACTED>"),
]


def inspect_pre(text):
    for pat in INJECTION_PATTERNS:
        if pat.search(text):
            return {"allowed": False, "reason": "prompt_injection_detected", "text": text, "redactions": 0}
    redactions = 0
    cleaned = text
    for pat, repl in PII_PATTERNS:
        cleaned, count = pat.subn(repl, cleaned)
        redactions += count
    return {"allowed": True, "reason": "ok", "text": cleaned, "redactions": redactions}


def inspect_post(text):
    for pat in UNSAFE_OUTPUT_PATTERNS:
        if pat.search(text):
            return {"allowed": False, "reason": "unsafe_output_detected", "text": "[Blocked by post-call safety guardrail]"}
    return {"allowed": True, "reason": "ok", "text": text}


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
            self.respond_json(200, {"status": "ok", "service": "in-cluster-guardrail"})
            return
        if self.path == "/metrics":
            with LOCK:
                lines = [
                    "# TYPE guardrail_requests_total counter",
                    f"guardrail_requests_total {METRICS['requests_total']}",
                    "# TYPE guardrail_blocks_total counter",
                    f"guardrail_blocks_total {METRICS['blocks_total']}",
                    "# TYPE guardrail_pii_redactions_total counter",
                    f"guardrail_pii_redactions_total {METRICS['pii_redactions_total']}",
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
        text = str(body.get("text", ""))

        with LOCK:
            METRICS["requests_total"] += 1

        if self.path == "/guardrail/pre":
            res = inspect_pre(text)
            with LOCK:
                if not res["allowed"]:
                    METRICS["blocks_total"] += 1
                METRICS["pii_redactions_total"] += res["redactions"]
            self.respond_json(200 if res["allowed"] else 400, res)
            return

        if self.path == "/guardrail/post":
            res = inspect_post(text)
            with LOCK:
                if not res["allowed"]:
                    METRICS["blocks_total"] += 1
            self.respond_json(200 if res["allowed"] else 400, res)
            return

        self.respond_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        LOGGER.info(fmt, *args)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
