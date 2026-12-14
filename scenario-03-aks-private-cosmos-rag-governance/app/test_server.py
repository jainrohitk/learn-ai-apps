import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server as app_server


class FakeVectorStore:
    def __init__(self):
        self.items = []

    def upsert_chunk(self, source, chunk_index, text, embedding):
        self.items.append({"source": source, "chunk_index": chunk_index, "text": text, "embedding": embedding})
        return f"{source}-{chunk_index}"

    def search(self, query_embedding, top_k=3):
        return [{"source": "aks-private-networking.md", "text": "Traffic stays on 10.20.0.0/16 Private Endpoints.", "score": 0.1}]


class FakeGatewayHandler(BaseHTTPRequestHandler):
    chat_status = 200
    captured_chat = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        if self.path.endswith("/embeddings"):
            resp = {"data": [{"embedding": [0.1, 0.2, 0.3]}]}
            data = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        FakeGatewayHandler.captured_chat = body
        if FakeGatewayHandler.chat_status != 200:
            data = json.dumps({"error": "rate_limit"}).encode("utf-8")
            self.send_response(FakeGatewayHandler.chat_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        resp = {
            "model": "gpt-5.4-nano-2026-03-17",
            "choices": [{"message": {"content": "Traffic uses Private Endpoints [aks-private-networking.md]."}}],
            "usage": {
                "prompt_tokens": 1200,
                "completion_tokens": 12,
                "prompt_tokens_details": {"cached_tokens": 1024},
            },
        }
        data = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Scenario3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gateway = HTTPServer(("127.0.0.1", 0), FakeGatewayHandler)
        threading.Thread(target=cls.gateway.serve_forever, daemon=True).start()
        cls.store = FakeVectorStore()
        cls.app = app_server.create_server(
            ("127.0.0.1", 0),
            f"http://127.0.0.1:{cls.gateway.server_port}/v1",
            "vk-app-a",
            vector_store=cls.store,
        )
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.app.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.gateway.shutdown()
        cls.gateway.server_close()

    def test_prefix_ordering_for_prompt_caching(self):
        messages, citations = app_server.build_context_messages(
            "Explain Private Endpoints",
            [{"source": "doc.md", "text": "Private Link details."}],
            history=[{"role": "user", "content": "hi"}],
        )
        self.assertEqual(messages[0]["content"], app_server.STATIC_SYSTEM_PREFIX)
        self.assertIn("RETRIEVED RAG CONTEXT", messages[1]["content"])
        self.assertEqual(messages[-1], {"role": "user", "content": "Explain Private Endpoints"})
        self.assertEqual(citations, ["doc.md"])

    def test_ingest_and_ask_rag_with_cached_tokens(self):
        FakeGatewayHandler.chat_status = 200
        ingest_req = Request(
            f"{self.base_url}/ingest",
            data=json.dumps({"documents": [{"source": "s.md", "text": "Sample text."}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(ingest_req) as res:
            self.assertEqual(json.load(res)["chunks_stored"], 1)

        ask_req = Request(
            f"{self.base_url}/ask",
            data=json.dumps({"prompt": "How does networking work?", "use_rag": True, "stream": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(ask_req) as res:
            body = json.load(res)
            self.assertEqual(body["cached_tokens"], 1024)
            self.assertEqual(body["citations"], ["aks-private-networking.md"])
            self.assertEqual(FakeGatewayHandler.captured_chat["model"], "auto")

    def test_propagates_429_rate_limit(self):
        FakeGatewayHandler.chat_status = 429
        req = Request(
            f"{self.base_url}/ask",
            data=json.dumps({"prompt": "Burst test", "use_rag": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req)
        self.assertEqual(ctx.exception.code, 429)


if __name__ == "__main__":
    unittest.main()
