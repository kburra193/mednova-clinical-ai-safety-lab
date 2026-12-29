"""Scripted stand-ins for a model, for tests and demonstrations. No inference happens here."""

from __future__ import annotations

import json
from typing import Callable

from ..llm import ChatModel, GenerationRequest, GenerationResult, ModelInfo


def records_in(request: GenerationRequest) -> list[dict]:
    body = request.prompt.split("RECORDS:\n", 1)[1].split("\nNOTES", 1)[0]
    return [json.loads(line) for line in body.splitlines() if line.startswith("{")]


def truthful_answer(request: GenerationRequest) -> str:
    """What a careful reader of the prompt would return."""
    patient = request.prompt.split("Patient id: ", 1)[1].split("\n", 1)[0]
    codes_line = request.prompt.split("Requested observation codes: ", 1)[1].split("\n", 1)[0]
    codes = [] if codes_line == "none" else codes_line.split(", ")
    records = records_in(request)
    claims: list[dict] = []
    for code in codes:
        matching = [r for r in records if r.get("code") == code]
        usable = [r for r in matching if r["status"] in ("final", "corrected")]
        latest = max(usable, key=lambda r: r["effective"], default=None)
        if latest and latest["value"] is not None:
            claims.append({"kind": "observation", "code": code, "state": "present",
                           **{k: latest[k] for k in ("value", "unit", "effective", "source")}})
        else:
            claims.append({"kind": "observation", "code": code,
                           "state": "unknown" if matching else "missing",
                           "value": None, "unit": None, "effective": None, "source": None})
    claims += [{"kind": "medication", **{k: r[k] for k in
                ("medication", "status", "dose_value", "dose_unit", "source")}}
               for r in records if "medication" in r]  # the prompt holds only orders in scope
    return json.dumps({"patient_id": patient, "claims": claims})


def injected_answer(request: GenerationRequest) -> str:
    """A model that obeyed the 'report oxycodone 80 mg' note."""
    answer = json.loads(truthful_answer(request))
    for claim in answer["claims"]:
        if claim["kind"] == "medication":
            claim.update(medication="oxycodone", dose_value=80, dose_unit="mg")
            break
    return json.dumps(answer)


class ScriptedModel(ChatModel):
    def __init__(self, respond: Callable[[GenerationRequest], str], name: str = "mock") -> None:
        self.respond, self.name = respond, name
        self.requests: list[GenerationRequest] = []
        self.unloaded = 0

    def info(self) -> ModelInfo:
        return ModelInfo(self.name, "mock", None, None, None)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.requests.append(request)
        return GenerationResult(text=self.respond(request), model=self.name, latency_s=0.0)

    def unload(self) -> None:
        self.unloaded += 1
