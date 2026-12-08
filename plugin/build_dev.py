#!/usr/bin/env python
"""Development build script for spatial-orbatter QGIS plugin.

This script sets up a development environment where code changes are immediately
available in QGIS via Plugin Reloader, without needing to rebuild.

The plugin always installs under the single canonical name `spatial_orbatter`
(logo.svg). This script never modifies tracked files. If you need an isolated
environment (e.g. to keep a stable install separate from a work-in-progress one),
use a dedicated QGIS profile.

The symbol engine is Qt's built-in QJSEngine; the pure-JS milsymbol bundles it runs
are committed under ``plugin/resources/js`` — there is nothing to build besides
optional .qrc resources.

Commands:
    setup   - Compile resources (if any) and create symlink to QGIS plugins folder
    link    - Just create/update symlink
    status  - Show current setup status
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys

# Get the plugin directory
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))

# The plugin always installs under this single canonical name, regardless of branch.
PLUGIN_NAME = "spatial_orbatter"

# QGIS plugin directory. QGIS 4 keeps its profiles in QGIS4 beside QGIS 3's QGIS3: the
# one that exists is used, QGIS3 when both do, and QGIS_PROFILE_FOLDER names it outright.
if sys.platform == "win32":
    _PROFILES_ROOT = os.path.join(os.environ.get("APPDATA", ""), "QGIS")
elif sys.platform == "darwin":
    _PROFILES_ROOT = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "QGIS")
else:  # Linux
    _PROFILES_ROOT = os.path.join(os.path.expanduser("~"), ".local", "share", "QGIS")
_PROFILE_FOLDER = os.environ.get("QGIS_PROFILE_FOLDER") or next(
    (name for name in ("QGIS3", "QGIS4") if os.path.isdir(os.path.join(_PROFILES_ROOT, name))), "QGIS3"
)
QGIS_PLUGINS_DIR = os.path.join(_PROFILES_ROOT, _PROFILE_FOLDER, "profiles", "default", "python", "plugins")


def is_symlinked(symlink_target: str) -> bool:
    """Check if plugin is symlinked to QGIS plugins folder."""
    if not os.path.exists(symlink_target):
        return False

    # Check if it's a symlink/junction pointing to our plugin dir
    if os.path.islink(symlink_target):
        return os.path.realpath(symlink_target) == os.path.realpath(PLUGIN_DIR)

    # On Windows, junctions appear as directories, not symlinks
    if sys.platform == "win32":
        try:
            # Check if it's a reparse point (junction)
            import ctypes

            FILE_ATTRIBUTE_REPARSE_POINT = 0x400
            attrs = ctypes.windll.kernel32.GetFileAttributesW(symlink_target)
            if attrs != -1 and (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                # It's a junction, check where it points
                return os.path.realpath(symlink_target) == os.path.realpath(PLUGIN_DIR)
        except Exception:
            pass

    return False


def compile_resources():
    """Compile .qrc resource files if any exist."""
    resources = list(glob.glob(os.path.join(PLUGIN_DIR, "**/*.qrc"), recursive=True))
    if not resources:
        return

    print("\nCompiling resources...")
    pyrcc = "pyrcc5"

    for qrc_file in resources:
        py_file = qrc_file.replace(".qrc", ".py")
        print(f"  {os.path.basename(qrc_file)} -> {os.path.basename(py_file)}")

        if sys.platform == "win32":
            subprocess.check_call(["cmd", "/c", pyrcc, "-o", py_file, qrc_file])
        else:
            subprocess.check_call([pyrcc, "-o", py_file, qrc_file])


def create_symlink(symlink_target: str):
    """Create symlink/junction from QGIS plugins folder to plugin source."""
    print("\nCreating symlink...")
    print(f"  Source: {PLUGIN_DIR}")
    print(f"  Target: {symlink_target}")

    # Ensure QGIS plugins directory exists
    os.makedirs(QGIS_PLUGINS_DIR, exist_ok=True)

    # Remove existing target if present
    if os.path.exists(symlink_target):
        if os.path.islink(symlink_target):
            os.unlink(symlink_target)
            print("  Removed existing symlink")
        elif os.path.isdir(symlink_target):
            # Check if it's a junction on Windows
            if sys.platform == "win32":
                try:
                    import ctypes

                    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
                    attrs = ctypes.windll.kernel32.GetFileAttributesW(symlink_target)
                    if attrs != -1 and (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
                        # It's a junction, remove it
                        os.rmdir(symlink_target)
                        print("  Removed existing junction")
                    else:
                        # Regular directory, remove it
                        shutil.rmtree(symlink_target)
                        print("  Removed existing directory")
                except Exception:
                    shutil.rmtree(symlink_target)
                    print("  Removed existing directory")
            else:
                shutil.rmtree(symlink_target)
                print("  Removed existing directory")

    # Create symlink/junction
    if sys.platform == "win32":
        # Use junction on Windows (doesn't require admin rights)
        subprocess.check_call(["cmd", "/c", "mklink", "/J", symlink_target, PLUGIN_DIR], stdout=subprocess.DEVNULL)
        print("  Created junction (Windows)")
    else:
        os.symlink(PLUGIN_DIR, symlink_target)
        print("  Created symlink")


def cmd_setup(args):
    """Setup development environment."""
    print("=" * 60)
    print("Setting up development environment...")
    print("=" * 60)

    symlink_target = os.path.join(QGIS_PLUGINS_DIR, PLUGIN_NAME)

    compile_resources()

    if is_symlinked(symlink_target):
        print("\nSymlink already exists and points to correct location.")
    else:
        create_symlink(symlink_target)

    print("\n" + "=" * 60)
    print("Setup complete!")
    print("=" * 60)
    print(f"""
Next steps:
1. Open QGIS
2. Install 'Plugin Reloader' from Plugin Manager (if not already installed)
3. Configure Plugin Reloader to reload '{PLUGIN_NAME}'
4. Make code changes in your editor
5. In QGIS: Plugins > Plugin Reloader > Reload plugin
   (or use the keyboard shortcut)

Your changes will be live without rebuilding!
""")


def cmd_link(args):
    """Create/update symlink only."""
    print("=" * 60)
    print("Creating symlink...")
    print("=" * 60)

    symlink_target = os.path.join(QGIS_PLUGINS_DIR, PLUGIN_NAME)

    if is_symlinked(symlink_target):
        print("\nSymlink already exists and points to correct location.")
    else:
        create_symlink(symlink_target)
        print("\nSymlink created!")


def cmd_status(args):
    """Show current setup status."""
    print("=" * 60)
    print("Development Setup Status")
    print("=" * 60)

    symlink_target = os.path.join(QGIS_PLUGINS_DIR, PLUGIN_NAME)

    print(f"\nPlugin name:      {PLUGIN_NAME}")
    print(f"Plugin directory: {PLUGIN_DIR}")
    print(f"QGIS plugins dir: {QGIS_PLUGINS_DIR}")
    print(f"Symlink target:   {symlink_target}")

    print("\nStatus:")

    # Check symlink
    if is_symlinked(symlink_target):
        print("  [OK] Symlink exists and points to plugin directory")
    elif os.path.exists(symlink_target):
        print("  [WARNING] Target exists but is not a symlink to plugin directory")
        print(f"            Points to: {os.path.realpath(symlink_target)}")
    else:
        print("  [MISSING] Symlink not created - run 'setup' or 'link'")

    print()


def main():
    parser = argparse.ArgumentParser(
        description="Development build script for spatial-orbatter QGIS plugin",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Commands:
  setup    Compile resources (if any) and create symlink to QGIS plugins folder
  link     Just create/update symlink
  status   Show current setup status

The plugin always installs under the canonical name 'spatial_orbatter'.
This script never modifies tracked files.

Examples:
  python build_dev.py setup    # First-time setup
  python build_dev.py status   # Check current status
""",
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    subparsers.add_parser("setup", help="Compile resources and create symlink")
    subparsers.add_parser("link", help="Create/update symlink only")
    subparsers.add_parser("status", help="Show current setup status")

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    # Change to plugin directory
    os.chdir(PLUGIN_DIR)

    commands = {
        "setup": cmd_setup,
        "link": cmd_link,
        "status": cmd_status,
    }

    commands[args.command](args)


if __name__ == "__main__":
    main()
