"""Build the synthetic database:  python -m mednova_lab.synthetic.build"""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from ..fhir.store import build_database
from .generate import EDGE_CASES, generate


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/mednova.db"))
    args = parser.parse_args(argv)

    resources = generate()
    build_database(args.db, resources)  # validates every resource and reference
    args.db.with_name("edge_cases.json").write_text(json.dumps(EDGE_CASES, indent=2), encoding="utf-8")
    for kind, count in sorted(collections.Counter(r["resourceType"] for r in resources).items()):
        print(f"{count:4d}  {kind}")
    print(f"{len(resources):4d}  total, written to {args.db}")


if __name__ == "__main__":
    main()
