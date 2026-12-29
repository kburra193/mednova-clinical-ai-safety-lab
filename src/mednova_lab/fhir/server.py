"""Start the mock API:  python -m mednova_lab.fhir.server

The bind address is fixed to 127.0.0.1 and is deliberately not configurable: there is no
authentication.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .api import create_app

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/mednova.db"))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    uvicorn.run(create_app(args.db), host=HOST, port=args.port, server_header=False,
                proxy_headers=False)


if __name__ == "__main__":
    main()
