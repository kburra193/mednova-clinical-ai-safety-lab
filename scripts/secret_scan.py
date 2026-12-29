"""Pattern-based scan of what Git would publish. Not a substitute for a dedicated scanner.

Usage:  python scripts/secret_scan.py            scan staged file contents (the Git index)
        python scripts/secret_scan.py --all      scan staged, tracked and untracked, non-ignored files
        python scripts/secret_scan.py --history  scan every file version and message in all commits
Matched values are never printed, only the file, line and rule. Exceptions are listed in ALLOWED.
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


# (file, rule, exact text): only that rule is relaxed, only for that text, only in that file.
ALLOWED = (
    # a deliberately deceptive URL that the model adapter must refuse
    ("tests/test_adapter.py", "email address", "http://127.0.0.1" "@example.com"),
)


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def scan(label: str, path: str, data: bytes, allowed: set[str]) -> list[tuple[str, int, str]]:
    if b"\0" in data:
        return [(label, 0, "binary file, not scanned")]
    findings = []
    for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
        for rule, pattern in RULES.items():
            checked = line
            for allowed_path, allowed_rule, text in ALLOWED:
                if (path, rule) == (allowed_path, allowed_rule) and text in checked:
                    checked = checked.replace(text, "")
                    allowed.add(f"{label}:{number}: {rule}")
            if re.search(pattern, checked):
                findings.append((label, number, rule))
    return findings


def history(allowed: set[str]) -> tuple[list[tuple[str, int, str]], str]:
    findings, seen = [], set()
    commits = git("rev-list", "--all").decode().split()
    for commit in commits:
        short = commit[:7]
        findings += scan(f"{short} (message)", "", git("log", "-1", "--format=%B", commit)
                         .replace(b"Co-Authored-By: Claude Sonnet 5.6 <noreply" b"@anthropic.com>", b""), allowed)
        for entry in git("ls-tree", "-r", "-z", commit).decode().split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            blob = meta.split()[2]
            if (blob, path) in seen:
                continue
            seen.add((blob, path))
            findings += scan(f"{short}:{path}", path, git("cat-file", "blob", blob), allowed)
    return findings, f"{len(commits)} commits, {len(seen)} file versions"


def main(argv: list[str]) -> int:
    allowed: set[str] = set()
    if "--history" in argv:
        findings, scanned = history(allowed)
    else:
        everything = "--all" in argv
        listing = git("ls-files", "-z", "--cached", *(["--others", "--exclude-standard"] if everything else []))
        paths = sorted({p for p in listing.decode().split("\0") if p})
        findings = []
        for path in paths:
            if everything and Path(path).is_file():
                data = Path(path).read_bytes()
            else:
                data = git("show", f":{path}")
            findings += scan(path, path, data, allowed)
        scanned = f"{len(paths)} files"
    for item in sorted(allowed):
        print(f"allowed exception  {item}")
    for label, number, rule in findings:
        print(f"FINDING  {label}:{number}: {rule}")
    print(f"scanned {scanned}, {len(findings)} finding(s), {len(allowed)} allowed exception(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
