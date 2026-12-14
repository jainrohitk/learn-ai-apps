import json
import logging
import os
import socket
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LOGGER = logging.getLogger("ai-lab-s2")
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
            "model": self.server.model_alias,
            "messages": [
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 300,
            "stream": False,
        }
        headers = {
            "Content-Type": "application/json",
            "x-request-id": request_id,
        }
        if self.server.gateway_api_key:
            headers["Authorization"] = f"Bearer {self.server.gateway_api_key}"

        request = Request(
            self.server.gateway_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(request, timeout=90) as response:
                result = json.load(response)
            answer = result["choices"][0]["message"]["content"]
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("Missing answer")
            model = result.get("model")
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
            "app=%s request_id=%s model=%s status=200",
            self.server.app_name, request_id, model,
        )
        self.respond(200, {
            "app": self.server.app_name,
            "requested_alias": self.server.model_alias,
            "model": model,
            "answer": answer,
            "usage": result.get("usage"),
            "request_id": request_id,
        })

    def log_message(self, format_string, *args):
        LOGGER.info("%s %s", self.server.app_name, format_string % args)


def create_server(address, gateway_url, gateway_api_key, model_alias="auto", app_name="ai-assistant"):
    server = ThreadingHTTPServer(address, Handler)
    server.app_name = app_name
    server.gateway_url = gateway_url.rstrip("/")
    server.gateway_api_key = gateway_api_key
    server.model_alias = model_alias
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    create_server(
        ("0.0.0.0", 8080),
        os.environ["GATEWAY_URL"],
        os.environ.get("GATEWAY_API_KEY", ""),
        os.environ.get("MODEL_ALIAS", "auto"),
    ).serve_forever()
