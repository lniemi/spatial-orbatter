#!/usr/bin/env python
"""The plugin's version numbers, as CONTRIBUTING.md ("Versions and releases") describes them.

A release is tagged ``vX.Y.Z`` on master and its number is written into
``plugin/metadata.txt`` beforehand by ``scripts/prepare_release.py``. A normal release
raises the minor number, a big one the major, a small fix the patch number. Builds from develop between releases are
numbered ``X.Y.N``: X.Y from the latest release tag, N its patch number plus the count of
commits merged into develop since that release (one per pull request), so a build never
shares a number with the release it follows. Nothing but the tags is needed to
work these out, so no workflow ever commits a version.

    python scripts/version.py dev            # number of a develop build at HEAD
    python scripts/version.py next [--major|--patch] # number the next release gets
    python scripts/version.py check-release  # metadata.txt's number, if it may follow the latest tag
    python scripts/version.py changelog      # metadata.txt's changelog entry for its version
"""

from __future__ import annotations

import argparse
import configparser
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
METADATA = REPO_ROOT / "plugin" / "metadata.txt"
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
NUMBER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

Version = tuple[int, int, int]


class VersionError(Exception):
    """A version that cannot be worked out or does not follow the rules."""


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True).stdout.strip()


def text(version: Version) -> str:
    return ".".join(str(part) for part in version)


def parse(number: str) -> Version:
    match = NUMBER.match(number.strip())
    if match is None:
        raise VersionError(f"{number!r} is not a MAJOR.MINOR.PATCH version")
    return (int(match[1]), int(match[2]), int(match[3]))


def latest_release() -> tuple[Version, str] | None:
    """The highest ``vX.Y.Z`` tag and its name, or None before the first release."""
    tags = [(tag, TAG.match(tag)) for tag in git("tag", "--list", "v*").split()]
    releases = [((int(m[1]), int(m[2]), int(m[3])), tag) for tag, m in tags if m]
    return max(releases) if releases else None


def next_release(major: bool = False, patch: bool = False) -> Version:
    latest = latest_release()
    if latest is None:
        raise VersionError("there is no vX.Y.Z tag yet; tag the first release by hand")
    (x, y, z), _tag = latest
    if major:
        return (x + 1, 0, 0)
    return (x, y, z + 1) if patch else (x, y + 1, 0)


def dev_build(ref: str = "HEAD") -> Version:
    """X.Y of the latest release, and its patch number plus the count of first-parent
    commits since it.

    A release tag sits on master's merge commit, which is not in develop's history, so
    the count starts where ``ref`` and the tag meet: the last commit released from
    develop. Between a prepare pull request and its release the tag has not moved yet,
    so those builds keep the previous release's numbers and never outrank the release.
    """
    latest = latest_release()
    if latest is None:
        raise VersionError("there is no vX.Y.Z tag yet; tag the first release by hand")
    (x, y, z), tag = latest
    base = git("merge-base", ref, tag)
    count = int(git("rev-list", "--count", "--first-parent", f"{base}..{ref}"))
    if count == 0:
        raise VersionError(f"{ref} is the commit released as {tag}; there is nothing new to build")
    return (x, y, z + count)


def metadata() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(METADATA, encoding="utf-8")
    return parser


def metadata_version() -> str:
    return metadata()["general"]["version"].strip()


def check_release() -> Version:
    """metadata.txt's number, if it is one of the three that may follow the latest tag."""
    written = metadata_version()
    latest = latest_release()
    try:
        version = parse(written)
    except VersionError:
        raise VersionError(
            f"plugin/metadata.txt says version={written}, which is not MAJOR.MINOR.PATCH. "
            "Run scripts/prepare_release.py on develop before releasing."
        ) from None
    if latest is None:
        return version
    (x, y, z), tag = latest
    allowed = [(x, y + 1, 0), (x + 1, 0, 0), (x, y, z + 1)]
    if version not in allowed:
        raise VersionError(
            f"plugin/metadata.txt says version={written}, but after {tag} a release must be "
            f"{text(allowed[0])} (normal), {text(allowed[1])} (big) or {text(allowed[2])} (a fix). A merge "
            "into master is a release: run scripts/prepare_release.py on develop first "
            "(with --major for a big one, --patch for a fix)."
        )
    return version


def changelog_entry(version: str) -> str:
    """The lines under ``version`` in metadata.txt's changelog, for the release notes."""
    lines = metadata()["general"].get("changelog", "").strip().splitlines()
    entry: list[str] = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if NUMBER.match(stripped):
            if inside:
                break
            inside = stripped == version
            continue
        if inside and stripped:
            entry.append(stripped)
    return "\n".join(entry)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    dev = commands.add_parser("dev", help="number of a develop build")
    dev.add_argument("--ref", default="HEAD")
    following = commands.add_parser("next", help="number the next release gets")
    following.add_argument("--major", action="store_true")
    following.add_argument("--patch", action="store_true")
    commands.add_parser("check-release", help="metadata.txt's number, if it may follow the latest tag")
    log = commands.add_parser("changelog", help="metadata.txt's changelog entry")
    log.add_argument("version", nargs="?")
    args = parser.parse_args()

    try:
        if args.command == "dev":
            print(text(dev_build(args.ref)))
        elif args.command == "next":
            print(text(next_release(args.major, args.patch)))
        elif args.command == "check-release":
            print(text(check_release()))
        elif args.command == "changelog":
            print(changelog_entry(args.version or metadata_version()))
    except VersionError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
