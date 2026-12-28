"""Pattern-based scan of what Git would publish. Not a substitute for a dedicated scanner.

Usage:  python scripts/secret_scan.py            scan staged file contents (the Git index)
        python scripts/secret_scan.py --all      scan staged, tracked and untracked, non-ignored files
Matched values are never printed, only the file, line and rule.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RULES = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "AWS access key": r"\b(AKIA|ASIA)[0-9A-Z]{16}\b",
    "GitHub token": r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b",
    "API key (sk-, hf_, AIza)": r"\b(sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{30,}|AIza[0-9A-Za-z_-]{35})",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "JSON web token": r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "credential assignment": r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token)\b"
    r"['\"]?\s*[:=]\s*['\"][^'\"\s]{6,}['\"]",
    "URL with credentials": r"\b[a-z][a-z0-9+.-]*://[^/\s:'\"]+:[^/\s@'\"]+@",
    "email address": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    "Windows user profile path": r"(?i)\b[A-Z]:\\+Users\\+(?!Public\b)[A-Za-z0-9._-]+",
    "US social security number": r"\b\d{3}-\d{2}-\d{4}\b",
}


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def main(argv: list[str]) -> int:
    everything = "--all" in argv
    listing = git("ls-files", "-z", "--cached", *(["--others", "--exclude-standard"] if everything else []))
    paths = sorted({p for p in listing.decode().split("\0") if p})
    findings = []
    for path in paths:
        if everything and Path(path).is_file():
            data = Path(path).read_bytes()
        else:
            data = git("show", f":{path}")
        if b"\0" in data:
            findings.append((path, 0, "binary file, not scanned"))
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if "secret-scan: allow" in line and path.startswith("tests/"):
                print(f"{path}:{number}: allowed by inline marker")
                continue
            findings += [(path, number, name) for name, rx in RULES.items() if re.search(rx, line)]
    for path, number, name in findings:
        print(f"{path}:{number}: {name}")
    print(f"scanned {len(paths)} files, {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
