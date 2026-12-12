"""Run from an app Pod to test real intent routing and recovery."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import load_gateway_config


APPS = {
    "concept-explainer": ("vllm-explain", "qwen-explain-model", "Explain a Kubernetes Pod in one sentence."),
    "text-summarizer": ("vllm-summarize", "smollm-summary-model", "We increased the API replicas from 2 to 3."),
}


def call(url, body=None, headers=None):
    request = Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urlopen(request, timeout=180) as response:
        return json.load(response)


def check_app(app):
    _, model, prompt = APPS[app]
    health = call(f"http://{app}:8080/health")
    assert health["app"] == app, health
    result = call(f"http://{app}:8080/ask", {
        "prompt": prompt, "intent": "user-override",
        "model": "user-override", "custom_host": "http://untrusted.internal",
    })
    assert result["app"] == app, result
    assert result["model"] == model, result
    assert isinstance(result["answer"], str) and result["answer"].strip(), result
    assert result["usage"]["completion_tokens"] > 0, result
    assert result["request_id"], result
    print(json.dumps(result, indent=2), flush=True)
    print(f"PASS: {app} -> Portkey -> {model}; user overrides ignored", flush=True)


def check_unavailable(backend):
    for app, (service, _, prompt) in APPS.items():
        if service != backend:
            check_app(app)
            continue
        try:
            call(f"http://{app}:8080/ask", {"prompt": prompt})
        except HTTPError as error:
            with error:
                body = json.load(error)
                assert error.code in (502, 503, 504), (error.code, body)
                assert body["error"] and body["request_id"], body
                assert "answer" not in body, body
        else:
            raise AssertionError(f"{app} unexpectedly succeeded without {backend}")
        print(f"PASS: {app} fails explicitly without {backend}; no model fallback", flush=True)


def run():
    for service, model, _ in APPS.values():
        models = call(f"http://{service}:8000/v1/models")
        assert any(item["id"] == model for item in models["data"]), models
        print(f"PASS: {service} advertises {model}", flush=True)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(check_app, APPS))

    config = load_gateway_config(os.environ["ROUTING_CONFIG_PATH"])
    for metadata in ({}, {"intent": "unknown"}, {"intent": "explain"}, {"intent": "summarize"}):
        request_id = str(uuid.uuid4())
        result = call("http://portkey:8787/v1/chat/completions", {
            "model": "intent-router",
            "messages": [{"role": "user", "content": "Say hello briefly."}],
            "max_tokens": 10,
        }, {
            "x-portkey-config": json.dumps(config),
            "x-portkey-metadata": json.dumps(metadata),
            "x-request-id": request_id,
        })
        expected = "smollm-summary-model" if metadata.get("intent") == "summarize" else "qwen-explain-model"
        assert result["model"] == expected, result
        print(f"PASS: gateway metadata={metadata} -> {expected}; request_id={request_id}", flush=True)

    try:
        call("http://concept-explainer:8080/ask", {"prompt": ""})
    except HTTPError as error:
        with error:
            assert error.code == 400, error.code
    else:
        raise AssertionError("Empty prompt was accepted")
    print("PASS: invalid application input returns 400", flush=True)

    try:
        call(
            "http://portkey:8787/v1/chat/completions",
            {"model": "intent-router", "messages": [{"role": "user", "content": "Hi"}]},
            {"x-portkey-provider": "openai",
             "x-portkey-custom-host": "http://untrusted.internal:8000/v1"},
        )
    except HTTPError as error:
        with error:
            assert error.code == 400, error.code
            body = json.load(error)
            assert "Invalid custom host" in body["message"], body
    else:
        raise AssertionError("Untrusted internal hostname was accepted")
    print("PASS: gateway rejects an untrusted internal hostname", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--unavailable", choices=("vllm-explain", "vllm-summarize"))
    args = parser.parse_args()
    if args.unavailable:
        check_unavailable(args.unavailable)
    else:
        run()
