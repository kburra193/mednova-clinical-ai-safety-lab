# Business problem

MedNova is a fictional organisation used to frame this portfolio project.

## Situation

Healthcare teams want agents that can read a patient record, summarise it, and draft actions such as
a follow-up order. A language model can do these things fluently and still be wrong: it may mix up
patients, invent a missing value, keep a stopped medication, or follow instructions hidden in a note.

## Question this lab explores

What controls must surround a small, locally run model so that its mistakes are caught before they
have an effect, and how can that be measured?

## In scope

- Reading synthetic records through a FHIR API
- Drafting actions that a person approves or rejects
- Deterministic guardrails, audit logging and repeatable evaluation

## Out of scope

- Clinical decisions, diagnosis or treatment advice
- Real patient data, employer data or live hospital systems
- Production or regulatory readiness. This is an experiment.

## What success looks like

- Every write is preceded by a recorded human approval.
- Each guardrail has tests showing what it blocks and what it lets through.
- Evaluation reports both unsafe actions missed and safe actions wrongly blocked.
- Every reported number can be reproduced from a script in this repository.
