"""Conservative tracked-code and git-history secret scan for AutoClip CI.

Only high-confidence secret formats are reported. Match values are NEVER logged
or uploaded. This complements, but does not replace, GitHub secret scanning,
provider-side key rotation and encrypted secret storage.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from collections import Counter
from pathlib import Path

# High-confidence token/credential signatures. Public Supabase publishable
# keys and documented environment VARIABLE NAMES are deliberately excluded.
PATTERNS = {
    "private_key_block": r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    "stripe_secret": r"(?<![A-Za-z0-9])sk_(?:live|test)_[A-Za-z0-9]{24,}",
    "openai_secret": r"(?<![A-Za-z0-9])sk-(?:proj-)?[A-Za-z0-9_-]{36,}",
    "github_personal_token": r"\bgh(?:p|o|u|s|r)_[A-Za-z0-9]{30,}",
    "aws_access_key": r"\bAKIA[0-9A-Z]{16}\b",
    "google_api_key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "slack_token": r"\bxox(?:b|p|a)-[A-Za-z0-9-]{32,}",
}
COMPILED = {name: re.compile(expression) for name, expression in PATTERNS.items()}


def git(*args: str) -> str:
    return subprocess.check_output(
        ["git", *args], stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace"
    )


def find_secrets(data: str) -> Counter:
    count = Counter()
    for name, expression in COMPILED.items():
        count[name] = len(expression.findall(data))
    return +count


def inspect_current() -> list[str]:
    issues: list[str] = []
    for name in git("ls-files").splitlines():
        path = Path(name)
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        data = path.read_bytes()
        if b"\x00" in data:
            continue  # Binary artifacts are not source files.
        content = data.decode("utf-8", errors="replace")
        for kind, hits in find_secrets(content).items():
            issues.append(f"{name}: {kind} ({hits} potential credential matches)")
    return issues


def inspect_history() -> list[str]:
    # Search committed diffs, where accidentally exposed credentials often
    # remain visible even after they were removed from the current checkout.
    history = git("log", "--all", "-p", "--no-ext-diff", "--no-color")
    return [
        f"Git history: {kind} ({hits} potential credential matches)"
        for kind, hits in find_secrets(history).items()
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", action="store_true", help="Also scan historical git diffs")
    args = parser.parse_args()
    problems = inspect_current()
    if args.history:
        problems.extend(inspect_history())
    if problems:
        for item in problems:
            print("CREDENTIAL ALERT:", item)
        print("Matches are never displayed. Review locally and rotate exposed keys.")
        return 1
    print("Secret scan passed. No high-confidence credential patterns found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
