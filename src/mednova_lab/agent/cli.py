"""Command-line demonstration. Each command is a new process, so approval really does resume.

  python -m mednova_lab.agent.cli run --patient pt-007 --medications --model mock-truthful
  python -m mednova_lab.agent.cli show RUN_ID
  python -m mednova_lab.agent.cli approve RUN_ID --digest DIGEST --approver sim-reviewer
  python -m mednova_lab.agent.cli reject RUN_ID --digest DIGEST --approver sim-reviewer
  python -m mednova_lab.agent.cli recover RUN_ID

Authorization is SIMULATED: --actor and --approver are taken at their word.
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn

from ..fhir.api import create_app
from ..safety import AuthorizationContext, JsonlAuditLog
from .mock import ScriptedModel, injected_answer, truthful_answer
from .models import ModelRouter, Selection
from .records import HttpRecords
from .workflow import REVIEWER_ROLE, AgentTask, ReviewerContext, RunError, Workflow

PATIENTS = frozenset(f"pt-{n:03d}" for n in range(1, 21))


class DemoAuthorizer:
    """Fixed simulated actors. This is not authentication."""

    ACTORS = {  # name: (patients, roles)
        "sim-requester": (PATIENTS, frozenset()),
        "sim-reviewer": (PATIENTS, frozenset({REVIEWER_ROLE})),
        "sim-limited": (frozenset({"pt-001"}), frozenset({REVIEWER_ROLE})),
    }

    def context_for(self, actor: str) -> AuthorizationContext | None:
        entry = self.ACTORS.get(actor)
        return AuthorizationContext(actor, entry[0]) if entry else None

    def reviewer_for(self, user: str) -> ReviewerContext | None:
        entry = self.ACTORS.get(user)
        return ReviewerContext(user, entry[1], entry[0]) if entry else None


class MockRouter(ModelRouter):
    def __init__(self, respond, name: str) -> None:
        super().__init__(factory=lambda _: None)
        self.respond, self.name = respond, name

    def select(self, choice: str) -> Selection:
        return Selection(ScriptedModel(self.respond, self.name), self.name, "mock_requested")


@contextmanager
def local_fhir(db_path: Path):
    """Run the read-only FHIR API on a free loopback port for the duration of one command."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(db_path), host="127.0.0.1", port=port,
                                           log_level="warning", server_header=False, proxy_headers=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise RuntimeError("the local FHIR API did not start")
            time.sleep(0.05)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as client:
            yield HttpRecords(client)
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=Path("data/mednova.db"))
    parser.add_argument("--data-dir", type=Path, default=Path("data/agent"))
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--patient", required=True)
    run.add_argument("--observations", nargs="*", default=[], metavar="LOINC")
    scope = run.add_mutually_exclusive_group()
    scope.add_argument("--medications", action="store_true", help="current (active) orders only")
    scope.add_argument("--medication-history", action="store_true", help="all orders, including stopped")
    run.add_argument("--no-notes", action="store_true")
    run.add_argument("--model", default="auto",
                     choices=["auto", "primary", "fallback", "mock-truthful", "mock-injected"])
    run.add_argument("--actor", default="sim-requester")
    for name in ("show", "approve", "reject", "recover"):
        sub = commands.add_parser(name)
        sub.add_argument("run_id")
        if name in ("approve", "reject"):
            sub.add_argument("--digest", required=True)
            sub.add_argument("--approver", required=True)
    args = parser.parse_args(argv)

    router = ModelRouter()
    choice = getattr(args, "model", "auto")
    if choice.startswith("mock-"):
        respond = truthful_answer if choice == "mock-truthful" else injected_answer
        router = MockRouter(respond, choice)

    with local_fhir(args.db) as records:
        workflow = Workflow(records, JsonlAuditLog(args.data_dir / "audit.jsonl"), DemoAuthorizer(),
                            args.data_dir, router)
        try:
            if args.command == "run":
                view = workflow.start(AgentTask(
                    patient_id=args.patient, observations=tuple(args.observations),
                    medications=args.medications or args.medication_history,
                    medication_history=args.medication_history, include_notes=not args.no_notes,
                    model_choice="auto" if choice.startswith("mock-") else choice), args.actor)
            elif args.command == "show":
                view = workflow.view(args.run_id)
            elif args.command == "recover":
                view = workflow.recover(args.run_id)
            else:
                view = workflow.resume(args.run_id, digest=args.digest,
                                       approve=args.command == "approve", approver=args.approver)
            print(json.dumps(view, indent=2))
            return 0
        except RunError as exc:
            print(f"error: {exc}")
            return 2
        finally:
            workflow.close()


if __name__ == "__main__":
    raise SystemExit(main())
