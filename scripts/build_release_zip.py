#!/usr/bin/env python
"""Build the self-contained release ZIP of the spatial-orbatter plugin.

End users install the resulting ZIP via QGIS "Install from ZIP" with no extra steps.
The symbol engine is Qt's built-in ``QJSEngine`` (shipped inside QGIS itself), and the
pure-JS milsymbol bundles it runs are committed under ``plugin/resources/js`` — so the
plugin tree is pure Python + JS and one ZIP works on every OS, architecture and Python
version. No wheels are downloaded and nothing is compiled.

Usage:
    python scripts/build_release_zip.py --version 0.3.0 --out dist
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
PLUGIN_DIR = os.path.join(REPO_ROOT, "plugin")

#: The folder inside the zip, which is the Python package QGIS imports: plugins.qgis.org
#: takes only a valid identifier. The zip file keeps the project's hyphenated name.
PLUGIN_NAME = "spatial_orbatter"
ZIP_NAME = "spatial-orbatter"

# Files/dirs excluded from the shipped plugin tree: dev-only scripts, tests, caches,
# the empty submodule, and any locally built libs/ leftovers.
STAGE_IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "tests",
    "libs",
    "build_dev.py",
    "qgis_plugin_tools",
    ".gitattributes",
    ".gitignore",
    ".mypy_cache",
    ".pytest_cache",
)


def make_zip(stage_root: str, out_path: str) -> None:
    """Zip ``stage_root`` so the archive root is the single ``spatial_orbatter/`` folder."""
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(stage_root):
            for fn in files:
                full = os.path.join(root, fn)
                zf.write(full, os.path.relpath(full, stage_root))


def stamp_version(plugin_stage: str, version: str) -> None:
    """Write the build's number into the zip's metadata.txt: the repository keeps the last
    release's number there, and QGIS offers upgrades by this one."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return
    path = os.path.join(plugin_stage, "metadata.txt")
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    lines = [f"version={version}" if line.startswith("version=") else line for line in lines]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def build_zip(version: str, out_dir: str) -> str:
    """Build the universal zip; returns the output path."""
    print("\n=== Building release zip ===")
    work = tempfile.mkdtemp(prefix="sob-release-")
    try:
        stage_root = os.path.join(work, "stage")
        plugin_stage = os.path.join(stage_root, PLUGIN_NAME)
        shutil.copytree(PLUGIN_DIR, plugin_stage, ignore=STAGE_IGNORE)

        stamp_version(plugin_stage, version)
        # The QGIS plugin repository asks for the licence in the package, as a plain file
        # of this name; the repository keeps its one copy at the root.
        shutil.copy2(os.path.join(REPO_ROOT, "LICENSE"), os.path.join(plugin_stage, "LICENSE"))

        for required in ("LICENSE", "README.md", "metadata.txt"):
            if not os.path.isfile(os.path.join(plugin_stage, required)):
                raise SystemExit(f"ERROR: {required} missing from stage")

        js_dir = os.path.join(plugin_stage, "resources", "js")
        for bundle in ("milsymbol.js", "milstandard.js"):
            if not os.path.isfile(os.path.join(js_dir, bundle)):
                raise SystemExit(f"ERROR: bundled JS missing from stage: resources/js/{bundle}")

        os.makedirs(out_dir, exist_ok=True)
        asset = f"{ZIP_NAME}-{version}.zip"
        out_path = os.path.abspath(os.path.join(out_dir, asset))
        make_zip(stage_root, out_path)
        size_mb = os.path.getsize(out_path) / (1024 * 1024)
        print(f"Built {out_path} ({size_mb:.1f} MB)")
        return out_path
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True, help="Version string for the asset filename (e.g. 0.3.0 or dev)")
    parser.add_argument("--out", default="dist", help="Output directory (default: dist)")
    args = parser.parse_args()

    path = build_zip(args.version, args.out)
    print(f"\nDone. Built:\n  {path}")


if __name__ == "__main__":
    main()
