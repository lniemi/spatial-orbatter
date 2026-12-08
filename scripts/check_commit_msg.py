#!/usr/bin/env python
"""Conventional Commits checker for the commit-msg hook.

Enforces `type(scope): subject`, e.g. `feat(core): add MD5 cache`.
See CONTRIBUTING.md for the allowed types and scopes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TYPES = (
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "perf",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
)

# type(optional-scope)(optional !): subject
PATTERN = re.compile(
    rf"^(?:{'|'.join(TYPES)})(\([a-z0-9\-]+\))?!?: .+",
)

# Lines pre-commit / git may prepend that we should skip.
IGNORE_PREFIXES = ("merge ", "revert ", "fixup!", "squash!", "#")


def main() -> int:
    if len(sys.argv) < 2:
        print("commit-msg hook: no message file provided", file=sys.stderr)
        return 1

    msg = Path(sys.argv[1]).read_text(encoding="utf-8")
    subject = next(
        (ln for ln in msg.splitlines() if ln.strip() and not ln.startswith("#")),
        "",
    ).strip()

    if subject.lower().startswith(IGNORE_PREFIXES):
        return 0

    if PATTERN.match(subject):
        return 0

    print("Commit message does not follow Conventional Commits.")
    print(f"  Got:      {subject!r}")
    print("  Expected: <type>(<scope>): <subject>")
    print(f"  Types:    {', '.join(TYPES)}")
    print("  Example:  feat(core): add MD5 cache for SIDC lookups")
    print("\nSee CONTRIBUTING.md for details.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
