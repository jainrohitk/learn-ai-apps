import json
import logging
import os
import socket
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


INSTRUCTIONS = {
    "concept-explainer": (
        "You are an infrastructure tutor. Explain the issue briefly and simply. "
        "Do not invent missing facts."
    ),
    "text-summarizer": (
        "Write a brief infrastructure change summary using only the supplied facts."
    ),
}
INTENTS = {"concept-explainer": "explain", "text-summarizer": "summarize"}
LOGGER = logging.getLogger("ai-lab")
MAX_BODY_BYTES = 8192
INDEX_HTML = Path(__file__).with_name("index.html").read_bytes()


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(INDEX_HTML)))
            self.end_headers()
            self.wfile.write(INDEX_HTML)
            return
        if self.path != "/health":
            self.respond(404, {"error": "Not found"})
            return
        self.respond(200, {"status": "ok", "app": self.server.app_name})

    def do_POST(self):
        if self.path != "/ask":
            self.respond(404, {"error": "Not found"})
            return
        if self.headers.get_content_type() != "application/json":
            self.respond(415, {"error": "Use Content-Type: application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.respond(400, {"error": "Invalid Content-Length"})
            return
        if not 0 < length <= MAX_BODY_BYTES:
            self.respond(413, {"error": "Body must contain 1 to 8192 bytes"})
            return
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            self.respond(400, {"error": "Body must be valid JSON"})
            return
        if not isinstance(body, dict):
            self.respond(400, {"error": "Body must be a JSON object"})
            return
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 1000:
            self.respond(400, {"error": "prompt must contain 1 to 1000 characters"})
            return

        request_id = str(uuid.uuid4())
        payload = {
            "model": "intent-router",
            "messages": [
                {"role": "system", "content": INSTRUCTIONS[self.server.app_name]},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 100,
            "temperature": 0,
            "stream": False,
        }
        request = Request(
            self.server.gateway_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-portkey-config": json.dumps(self.server.gateway_config),
                "x-portkey-metadata": json.dumps({"intent": INTENTS[self.server.app_name]}),
                "x-portkey-trace-id": request_id,
                "x-request-id": request_id,
                "x-portkey-forward-headers": '["x-request-id"]',
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=120) as response:
                result = json.load(response)
            answer = result["choices"][0]["message"]["content"]
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Missing answer")
            model = result["model"]
            if not isinstance(model, str) or not model.strip():
                raise ValueError("Missing selected model")
        except HTTPError as error:
            upstream_status = error.code
            error.close()
            LOGGER.error(
                "app=%s request_id=%s upstream_status=%s",
                self.server.app_name, request_id, upstream_status,
            )
            self.respond(502, {
                "error": "Gateway or model rejected the request",
                "upstream_status": upstream_status,
                "request_id": request_id,
            })
            return
        except (TimeoutError, socket.timeout):
            LOGGER.error("request_id=%s upstream_timeout", request_id)
            self.respond(504, {"error": "AI request timed out", "request_id": request_id})
            return
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                LOGGER.error("request_id=%s upstream_timeout", request_id)
                self.respond(504, {"error": "AI request timed out", "request_id": request_id})
                return
            LOGGER.error("request_id=%s gateway_unreachable", request_id)
            self.respond(503, {"error": "Gateway unreachable", "request_id": request_id})
            return
        except (ValueError, KeyError, IndexError, TypeError):
            LOGGER.error("request_id=%s invalid_upstream_response", request_id)
            self.respond(502, {"error": "Invalid AI response", "request_id": request_id})
            return

        LOGGER.info(
            "app=%s request_id=%s intent=%s model=%s status=200",
            self.server.app_name, request_id, INTENTS[self.server.app_name], model,
        )
        self.respond(200, {
            "app": self.server.app_name,
            "model": model,
            "answer": answer,
            "usage": result.get("usage"),
            "request_id": request_id,
        })

    def log_message(self, format_string, *args):
        LOGGER.info("%s %s", self.server.app_name, format_string % args)


def load_gateway_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not config.get("strategy") or not config.get("targets"):
        raise ValueError("Routing configuration must contain strategy and targets")
    return config


def create_server(address, app_name, gateway_url, gateway_config):
    if app_name not in INSTRUCTIONS:
        raise ValueError("APP_NAME must be concept-explainer or text-summarizer")
    server = ThreadingHTTPServer(address, Handler)
    server.app_name = app_name
    server.gateway_url = gateway_url.rstrip("/")
    server.gateway_config = gateway_config
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    create_server(
        ("0.0.0.0", 8080),
        os.environ["APP_NAME"],
        os.environ["GATEWAY_URL"],
        load_gateway_config(os.environ["ROUTING_CONFIG_PATH"]),
    ).serve_forever()
