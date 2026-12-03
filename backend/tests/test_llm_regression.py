"""Regression: get_genai_model() returns (model, key); callers must unpack it."""
import asyncio
import json

import app.services.llm as llm


class _Resp:
    def __init__(self, text):
        self.text = text


class _FakeModel:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def generate_content(self, contents=None, generation_config=None):
        self.calls += 1
        return _Resp(json.dumps(self.payload))


def test_call_llm_batch_uses_model_from_tuple(monkeypatch):
    model = _FakeModel({"Q1": {"answer": "The premium is 5000 rupees."}})
    monkeypatch.setattr(llm, "get_genai_model", lambda: (model, "key-1"))

    result = asyncio.run(llm.call_llm_batch(["prompt"]))

    assert model.calls == 1
    assert result == {"Q1": {"answer": "The premium is 5000 rupees."}}


def test_warmup_llm_uses_model_from_tuple(monkeypatch, capsys):
    model = _FakeModel({"Q1": {"answer": "ok"}})
    monkeypatch.setattr(llm, "get_genai_model", lambda: (model, "key-1"))

    asyncio.run(llm.warmup_llm())

    assert model.calls == 1
    assert "warmup failed" not in capsys.readouterr().out
