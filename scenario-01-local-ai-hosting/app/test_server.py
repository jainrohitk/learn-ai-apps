import io
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from server import INSTRUCTIONS, INTENTS, create_server


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(
            ("127.0.0.1", 0), "concept-explainer",
            "http://portkey:8787/v1",
            {"strategy": {"mode": "conditional", "default": "explain"}, "targets": []},
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def post(self, body):
        request = Request(
            self.base_url + "/ask",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_browser_page_is_available_for_both_apps_without_gateway(self):
        for app in INSTRUCTIONS:
            with self.subTest(app=app):
                self.server.app_name = app
                with patch("server.urlopen") as upstream:
                    with urlopen(self.base_url + "/", timeout=5) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers.get_content_type(), "text/html")
                        page = response.read().decode("utf-8")
                    with urlopen(self.base_url + "/health", timeout=5) as response:
                        self.assertEqual(json.load(response)["app"], app)
                self.assertIn('id="ask-form"', page)
                upstream.assert_not_called()

    def test_unknown_page_still_returns_not_found(self):
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base_url + "/missing", timeout=5)
        with caught.exception as error:
            self.assertEqual(error.code, 404)

    def test_both_apps_use_gateway_with_distinct_instructions(self):
        for app, model in (("concept-explainer", "qwen-explain-model"), ("text-summarizer", "smollm-summary-model")):
            with self.subTest(app=app):
                self.server.app_name = app
                response = io.BytesIO(json.dumps({
                    "model": model,
                    "choices": [{"message": {"content": "A generated answer"}}],
                    "usage": {"total_tokens": 25},
                }).encode())
                with patch("server.urlopen", return_value=response) as upstream:
                    status, result = self.post({
                        "prompt": "Explain a Pod.", "intent": "other",
                        "model": "user-override", "custom_host": "http://untrusted.internal",
                    })
                self.assertEqual(status, 200)
                self.assertEqual(result["app"], app)
                self.assertEqual(result["answer"], "A generated answer")
                self.assertEqual(result["model"], model)
                request = upstream.call_args.args[0]
                self.assertEqual(request.full_url, "http://portkey:8787/v1/chat/completions")
                self.assertIsNone(request.get_header("X-portkey-custom-host"))
                self.assertIsNone(request.get_header("X-portkey-provider"))
                self.assertEqual(json.loads(request.get_header("X-portkey-config")), self.server.gateway_config)
                self.assertEqual(json.loads(request.get_header("X-portkey-metadata")), {"intent": INTENTS[app]})
                self.assertEqual(request.get_header("X-request-id"), result["request_id"])
                self.assertEqual(json.loads(request.data)["model"], "intent-router")
                messages = json.loads(request.data)["messages"]
                self.assertEqual(messages[0]["content"], INSTRUCTIONS[app])
                self.assertEqual(messages[1]["content"], "Explain a Pod.")

    def test_invalid_prompts_never_call_gateway(self):
        for body in ([], {}, {"prompt": ""}, {"prompt": 4}, {"prompt": "x" * 1001}):
            with self.subTest(body=type(body).__name__):
                with patch("server.urlopen") as upstream:
                    status, _ = self.post(body)
                self.assertEqual(status, 400)
                upstream.assert_not_called()

    def test_upstream_http_errors_are_not_success_responses(self):
        error = HTTPError("http://portkey", 429, "Limit", {}, io.BytesIO(b"limit"))
        with patch("server.urlopen", side_effect=error):
            status, body = self.post({"prompt": "Hello"})
        self.assertEqual(status, 502)
        self.assertEqual(body["upstream_status"], 429)
        self.assertIn("request_id", body)

    def test_unreachable_gateway_is_visible(self):
        with patch("server.urlopen", side_effect=URLError("Connection refused")):
            status, body = self.post({"prompt": "Hello"})
        self.assertEqual(status, 503)
        self.assertEqual(body["error"], "Gateway unreachable")

    def test_timeout_is_visible(self):
        for error in (TimeoutError(), URLError(TimeoutError())):
            with self.subTest(error=type(error).__name__):
                with patch("server.urlopen", side_effect=error):
                    status, _ = self.post({"prompt": "Hello"})
                self.assertEqual(status, 504)

    def test_invalid_model_response_is_visible(self):
        for response in (
            b"not json", b'{"choices": []}', b'{"choices": [{}]}',
            b'{"choices":[{"message":{"content":"Answer"}}]}',
            b'{"model":"","choices":[{"message":{"content":"Answer"}}]}',
        ):
            with self.subTest(response=response):
                with patch("server.urlopen", return_value=io.BytesIO(response)):
                    status, _ = self.post({"prompt": "Hello"})
                self.assertEqual(status, 502)


if __name__ == "__main__":
    unittest.main()
