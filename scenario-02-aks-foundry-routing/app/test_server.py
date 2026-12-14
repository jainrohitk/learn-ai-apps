import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server as app_server


class FakeGatewayHandler(BaseHTTPRequestHandler):
    status = 200
    response_body = {
        "model": "azure/gpt-5.4-nano",
        "choices": [{"message": {"content": "A ConfigMap stores non-confidential configuration."}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21},
    }
    captured_headers = {}
    captured_body = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        FakeGatewayHandler.captured_headers = dict(self.headers)
        FakeGatewayHandler.captured_body = json.loads(self.rfile.read(length))
        data = json.dumps(FakeGatewayHandler.response_body).encode("utf-8")
        self.send_response(FakeGatewayHandler.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gateway = HTTPServer(("127.0.0.1", 0), FakeGatewayHandler)
        cls.gateway_thread = threading.Thread(target=cls.gateway.serve_forever, daemon=True)
        cls.gateway_thread.start()

        gw_url = f"http://127.0.0.1:{cls.gateway.server_port}/v1"
        cls.app = app_server.create_server(("127.0.0.1", 0), gw_url, "test-gateway-key", "auto")
        cls.app_thread = threading.Thread(target=cls.app.serve_forever, daemon=True)
        cls.app_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.app.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.gateway.shutdown()
        cls.gateway.server_close()

    def test_health(self):
        with urlopen(f"{self.base_url}/health") as res:
            self.assertEqual(res.status, 200)
            body = json.load(res)
            self.assertEqual(body["status"], "ok")

    def test_ask_sends_only_auto_and_prompt(self):
        FakeGatewayHandler.status = 200
        req = Request(
            f"{self.base_url}/ask",
            data=json.dumps({"prompt": "What is AKS?", "model": "gpt-4o"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as res:
            self.assertEqual(res.status, 200)
            body = json.load(res)
            self.assertEqual(body["requested_alias"], "auto")
            self.assertEqual(body["model"], "azure/gpt-5.4-nano")
            self.assertEqual(FakeGatewayHandler.captured_body["model"], "auto")
            self.assertEqual(len(FakeGatewayHandler.captured_body["messages"]), 1)
            self.assertEqual(FakeGatewayHandler.captured_headers.get("Authorization"), "Bearer test-gateway-key")

    def test_rejects_empty_prompt(self):
        req = Request(
            f"{self.base_url}/ask",
            data=json.dumps({"prompt": "   "}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
