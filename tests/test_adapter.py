import json

import httpx
import pytest

from mednova_lab.llm import GenerationRequest, ModelError, NonLocalInferenceError, OllamaModel


def fake_server(show: dict, seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/show":
            return httpx.Response(200, json=show)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "m:1b", "digest": "abc"}]})
        if request.url.path == "/api/chat":
            body = json.loads(request.content)
            assert body["stream"] is False
            return httpx.Response(200, json={
                "message": {"content": "{}"}, "eval_count": 10, "eval_duration": 2_000_000_000,
                "load_duration": 0, "done_reason": "stop"})
        return httpx.Response(500, text="boom")

    return httpx.MockTransport(handler)


@pytest.mark.parametrize("url", [
    "http://example.com:11434",
    "https://ollama.com",
    "http://192.168.1.20:11434",
    "http://0.0.0.0:11434",
    "http://127.0.0.1.example.com",
    "http://127.0.0.1@example.com",  # secret-scan: allow (deceptive URL under test)
])
def test_non_loopback_urls_are_refused(url):
    with pytest.raises(NonLocalInferenceError):
        OllamaModel("m:1b", base_url=url)


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://localhost:11434", "http://[::1]:11434"])
def test_loopback_urls_are_accepted(url):
    OllamaModel("m:1b", base_url=url).close()


@pytest.mark.parametrize("name", ["gpt-oss:120b-cloud", "kimi:cloud"])
def test_cloud_tags_are_refused(name):
    with pytest.raises(NonLocalInferenceError):
        OllamaModel(name)


def test_remote_model_is_refused_before_any_prompt_is_sent():
    seen: list[str] = []
    model = OllamaModel("m:1b", transport=fake_server({"remote_host": "https://ollama.com"}, seen))
    with pytest.raises(NonLocalInferenceError):
        model.generate(GenerationRequest(system="s", prompt="p"))
    assert "/api/chat" not in seen


def test_generate_maps_metrics():
    model = OllamaModel("m:1b", transport=fake_server({"details": {}}, []))
    result = model.generate(GenerationRequest(system="s", prompt="p"))
    assert (result.text, result.output_tokens_per_s, result.truncated) == ("{}", 5.0, False)
    assert model.info().digest == "abc"


def test_http_errors_become_model_errors():
    model = OllamaModel("m:1b", transport=fake_server({}, []))
    with pytest.raises(ModelError):
        model.server_version()


@pytest.mark.parametrize("think", [None, False])
def test_think_flag_is_sent_only_when_set(think):
    bodies = []

    def handler(request):
        if request.url.path == "/api/chat":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"message": {"content": "{}"}})
        return httpx.Response(200, json={"details": {}, "models": []})

    model = OllamaModel("m:1b", transport=httpx.MockTransport(handler), think=think)
    model.generate(GenerationRequest(system="s", prompt="p"))
    assert bodies[0].get("think") == think and ("think" in bodies[0]) == (think is not None)
