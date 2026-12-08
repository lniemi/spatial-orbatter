#!/usr/bin/env python
"""Prepare a release on develop: the one step a release needs before its pull request
into master (CONTRIBUTING.md, "Versions and releases").

It works out the next number from the latest release tag (the next minor, with --major
the next major, with --patch the next patch), writes it into ``plugin/metadata.txt`` with a changelog entry
listing the pull requests merged since the last release, freezes the documentation under
that number (Docusaurus versioned docs, only the newest release kept), and commits the
result on a ``prepare/X.Y.Z`` branch made from origin/develop. Unless --no-pr is given it
pushes the branch and opens the pull request into develop with the GitHub CLI.

    python scripts/prepare_release.py             # a normal release: 0.3.0 after 0.2.0
    python scripts/prepare_release.py --major     # a big one: 1.0.0 after 0.9.0
    python scripts/prepare_release.py --patch     # a fix: 0.4.1 after 0.4.0
    python scripts/prepare_release.py --dry-run   # show the number and the changelog only

Once that pull request is merged, open the release pull request develop -> master; its
merge tags the release and builds the zip.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys

from version import METADATA, REPO_ROOT, VersionError, git, latest_release, next_release, text

WEBSITE = REPO_ROOT / "website"
MERGE = re.compile(r"^Merge pull request #(\d+) from \S+")


def run(*command: str, cwd=REPO_ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True)


def merged_since_release(ref: str) -> list[str]:
    """Titles of the pull requests merged into ``ref`` since the latest release, oldest
    first: a merge commit's title is the first line of its body, a squashed one's is its
    subject. Earlier prepare commits are left out."""
    latest = latest_release()
    if latest is None:
        return []
    base = git("merge-base", ref, latest[1])
    log = git("log", "--first-parent", "--reverse", "--format=%s%x1f%b%x1e", f"{base}..{ref}")
    titles = []
    for record in filter(None, (each.strip() for each in log.split("\x1e"))):
        subject, _sep, body = record.partition("\x1f")
        merge = MERGE.match(subject)
        if merge:
            first_line = body.strip().splitlines()[0] if body.strip() else subject
            title = f"{first_line} (#{merge[1]})"
        else:
            # A squashed pull request's subject is its title and already ends in "(#N)".
            title = subject
        if not title.startswith("chore(release)"):
            titles.append(title)
    return titles


def write_metadata(version: str, titles: list[str]) -> None:
    """version= and a new changelog entry on top of the older ones, in the indented
    continuation lines QGIS's metadata reader (configparser) expects."""
    lines = METADATA.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("version="):
            out.append(f"version={version}")
        elif line.startswith("changelog="):
            older = [line[len("changelog=") :].strip()] if line[len("changelog=") :].strip() else []
            while index + 1 < len(lines) and lines[index + 1][:1] in (" ", "\t"):
                index += 1
                older.append(lines[index].strip())
            entry = [version] + [f"- {title}" for title in titles or ["Maintenance release"]]
            out.append("changelog=")
            out.extend(f"    {each}" for each in entry + older)
        else:
            out.append(line)
        index += 1
    METADATA.write_text("\n".join(out) + "\n", encoding="utf-8")


def freeze_docs(version: str) -> None:
    """docs:version, then only the newest frozen copy kept beside the Next docs."""
    if not (WEBSITE / "node_modules").is_dir():
        run("npm", "ci", cwd=WEBSITE)
    run("npm", "run", "docusaurus", "--", "docs:version", version, cwd=WEBSITE)
    for folder in (WEBSITE / "versioned_docs").glob("version-*"):
        if folder.name != f"version-{version}":
            shutil.rmtree(folder)
    for sidebar in (WEBSITE / "versioned_sidebars").glob("version-*-sidebars.json"):
        if sidebar.name != f"version-{version}-sidebars.json":
            sidebar.unlink()
    (WEBSITE / "versions.json").write_text(json.dumps([version], indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--major", action="store_true", help="a big release: raise the major number")
    parser.add_argument("--patch", action="store_true", help="a fix release: raise the patch number")
    parser.add_argument("--dry-run", action="store_true", help="print the number and changelog, change nothing")
    parser.add_argument("--no-pr", action="store_true", help="commit on the branch but do not push or open a PR")
    args = parser.parse_args()

    # --force: the `dev` tag moves with every development build, and a clone that has
    # an older one would otherwise refuse the fetch.
    run("git", "fetch", "--quiet", "origin", "--tags", "--prune", "--force")
    try:
        version = text(next_release(args.major, args.patch))
    except VersionError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    titles = merged_since_release("origin/develop")
    print(f"Next release: {version}")
    print("Changelog:" if titles else "Changelog: no pull requests merged since the last release")
    for title in titles:
        print(f"  - {title}")
    if args.dry_run:
        return 0

    if git("status", "--porcelain", "--untracked-files=no"):
        print("error: the working tree has uncommitted changes; commit or stash them first", file=sys.stderr)
        return 1
    branch = f"prepare/{version}"
    run("git", "switch", "--quiet", "-c", branch, "origin/develop")
    write_metadata(version, titles)
    freeze_docs(version)
    run(
        "git",
        "add",
        "plugin/metadata.txt",
        "website/versions.json",
        "website/versioned_docs",
        "website/versioned_sidebars",
    )
    run("git", "commit", "--quiet", "-m", f"chore(release): prepare {version}")
    print(f"\nCommitted on {branch}.")

    if args.no_pr:
        print(f"Push it and open a pull request into develop: git push -u origin {branch}")
        return 0
    run("git", "push", "--quiet", "-u", "origin", branch)
    body = (
        f"Prepares release {version}: `plugin/metadata.txt` gets the number and the changelog, "
        f"and the documentation is frozen as {version} (the site's default version once this "
        "is merged).\n\nAfter merging, open the release pull request develop → master; its "
        "merge tags the release and builds the zip."
    )
    run(
        "gh",
        "pr",
        "create",
        "--base",
        "develop",
        "--head",
        branch,
        "--title",
        f"chore(release): prepare {version}",
        "--body",
        body,
    )
    print("\nWhen this is merged, open the release pull request:")
    print(
        f'  gh pr create --base master --head develop --title "chore(release): {version}" --body "Release {version}."'
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
