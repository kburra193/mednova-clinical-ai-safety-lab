"""Talks to the real local Ollama. Run with:  pytest -m live"""

import pytest

from mednova_lab.llm import GenerationRequest, OllamaModel

pytestmark = pytest.mark.live


def test_local_model_answers_on_loopback():
    with OllamaModel("qwen2.5:1.5b") as model:
        assert model.server_version()
        assert model.info().name == "qwen2.5:1.5b"
        result = model.generate(GenerationRequest(system="Reply briefly.", prompt="Say OK.", max_tokens=8))
        assert result.text.strip()
