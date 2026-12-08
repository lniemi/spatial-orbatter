#!/usr/bin/env python3
"""Command-line client for the development QGIS.

    rc.py status
    rc.py wait                      # until the API answers (after start or reload)
    rc.py shot [TARGET] [-o FILE] [-w WIDTH]
    rc.py widgets [ROOT] [-d DEPTH]
    rc.py locate (--name NAME | --text TEXT)
    rc.py click (--name NAME | --text TEXT | X Y) [--double] [--right]
    rc.py press (--name NAME | --text TEXT)   # click inside Qt, no coordinates
    rc.py mouse ACTION X Y [--to X Y] [--target map|widget:NAME] [--button right] [--mod shift]
    rc.py key KEYS...               # xdotool key names, e.g. ctrl+s Escape
    rc.py type TEXT
    rc.py open SCENARIO.json        # send a local scenario file to the editor
    rc.py call METHOD ['{"json": "params"}']
    rc.py events [--since ID]       # print change events as they happen
    rc.py reload | restart

TARGET is screen, main, map, active or widget:<objectName>. The API port and token
come from .env next to this file, which setup.sh writes. Mouse and keyboard input
goes to the container's X display through xdotool.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent


def settings() -> dict:
    values = {}
    env_file = HERE / ".env"
    for line in env_file.read_text().splitlines() if env_file.exists() else ():
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    # matrix.sh runs several QGIS at once, each on its own port.
    for key in ("RC_PORT", "RC_TOKEN"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


def fetch(path: str, body: bytes | None = None, timeout: float = 300) -> bytes:
    env = settings()
    request = urllib.request.Request(
        f"http://127.0.0.1:{env['RC_PORT']}{path}",
        data=body,
        headers={"Authorization": f"Bearer {env['RC_TOKEN']}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def call(method: str, params: dict | None = None):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    reply = json.loads(fetch("/rpc", payload))
    if "error" in reply:
        error = reply["error"]
        sys.exit(f"{method} failed: {error['message']}\n{error.get('data') or ''}".rstrip())
    return reply["result"]


def stream_events(since: int | None) -> None:
    """Print the plugin's change events as they happen, one line each, until Ctrl+C."""
    env = settings()
    query = f"?{urlencode({'since': since})}" if since is not None else ""
    request = urllib.request.Request(
        f"http://127.0.0.1:{env['RC_PORT']}/events{query}", headers={"Authorization": f"Bearer {env['RC_TOKEN']}"}
    )
    fields: dict[str, str] = {}
    with urllib.request.urlopen(request) as response:
        for raw in response:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line:
                name, _, value = line.partition(":")
                fields[name] = value.strip()
            elif "event" in fields:
                print(fields.get("id", "-"), fields["event"], fields.get("data", ""), flush=True)
                fields = {}
            else:
                fields = {}


def wait(seconds: float = 90) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        try:
            return json.loads(fetch("/status", timeout=5))
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if time.monotonic() > deadline:
                sys.exit(f"no answer from the remote-control API after {seconds:.0f} s")
            time.sleep(1)


def xdotool(*args: str) -> None:
    # `sg docker` because a long-running session may predate the user's docker group.
    command = shlex.join(["docker", "compose", "exec", "-T", "-e", "DISPLAY=:99", "qgis", "xdotool", *args])
    subprocess.run(["sg", "docker", "-c", command], cwd=HERE, check=True)


def locate(name: str | None, text: str | None) -> list[int]:
    matches = call("dev.locate", {"name": name, "text": text})
    if not matches:
        sys.exit(f"nothing visible matches {name or text!r}")
    return matches[0]["rect"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("wait").add_argument("seconds", nargs="?", type=float, default=90)
    shot = commands.add_parser("shot")
    shot.add_argument("target", nargs="?", default="screen")
    shot.add_argument("-o", "--output")
    shot.add_argument("-w", "--width", type=int, default=0)
    widgets = commands.add_parser("widgets")
    widgets.add_argument("root", nargs="?", default="top")
    widgets.add_argument("-d", "--depth", type=int, default=4)
    for name in ("locate", "click"):
        sub = commands.add_parser(name)
        sub.add_argument("--name")
        sub.add_argument("--text")
        if name == "click":
            sub.add_argument("xy", nargs="*", type=int)
            sub.add_argument("--double", action="store_true")
            sub.add_argument("--right", action="store_true")
    press = commands.add_parser("press")
    press.add_argument("--name")
    press.add_argument("--text")
    mouse = commands.add_parser("mouse")
    mouse.add_argument("action", choices=("click", "double", "press", "move", "release", "drag"))
    mouse.add_argument("xy", nargs=2, type=int)
    mouse.add_argument("--to", nargs=2, type=int)
    mouse.add_argument("--target", default="map")
    mouse.add_argument("--button", default="left")
    mouse.add_argument("--mod", action="append", default=[])
    key = commands.add_parser("key")
    key.add_argument("keys", nargs="+")
    typing = commands.add_parser("type")
    typing.add_argument("text")
    opener = commands.add_parser("open")
    opener.add_argument("file")
    generic = commands.add_parser("call")
    generic.add_argument("method")
    generic.add_argument("params", nargs="?", default="{}")
    commands.add_parser("reload")
    commands.add_parser("restart")
    events = commands.add_parser("events")
    events.add_argument("--since", type=int)
    args = parser.parse_args()

    if args.command == "events":
        try:
            stream_events(args.since)
        except KeyboardInterrupt:
            pass
        return
    if args.command == "status":
        print(json.dumps(json.loads(fetch("/status")), indent=2))
    elif args.command == "wait":
        print(json.dumps(wait(args.seconds), indent=2))
    elif args.command == "shot":
        stamp = time.strftime("%H%M%S")
        output = Path(args.output) if args.output else HERE / "shots" / f"{args.target.replace(':', '-')}-{stamp}.png"
        output.parent.mkdir(parents=True, exist_ok=True)
        query = {"target": args.target, **({"width": args.width} if args.width else {})}
        output.write_bytes(fetch(f"/screenshot?{urlencode(query)}"))
        print(output)
    elif args.command == "widgets":
        print(json.dumps(call("dev.widgets", {"root": args.root, "depth": args.depth}), indent=1, ensure_ascii=False))
    elif args.command == "locate":
        print(json.dumps(call("dev.locate", {"name": args.name, "text": args.text}), indent=1, ensure_ascii=False))
    elif args.command == "click":
        if args.xy:
            x, y = args.xy
        else:
            left, top, width, height = locate(args.name, args.text)
            x, y = left + width // 2, top + height // 2
        button = "3" if args.right else "1"
        repeat = ["--repeat", "2"] if args.double else []
        xdotool("mousemove", str(x), str(y), "click", *repeat, button)
    elif args.command == "press":
        print(json.dumps(call("dev.click", {"name": args.name, "text": args.text})))
    elif args.command == "mouse":
        params = {
            "action": args.action,
            "pos": args.xy,
            "target": args.target,
            "button": args.button,
            "modifiers": args.mod,
        }
        if args.to:
            params["to"] = args.to
        print(json.dumps(call("dev.mouse", params)))
    elif args.command == "key":
        xdotool("key", *args.keys)
    elif args.command == "type":
        # "--" so text that starts with a minus is typed rather than read as an option.
        xdotool("type", "--delay", "20", "--", args.text)
    elif args.command == "open":
        scenario = json.loads(Path(args.file).read_text(encoding="utf-8"))
        print(json.dumps(call("scenario.open", {"scenario": scenario}), indent=2, ensure_ascii=False))
    elif args.command == "call":
        print(json.dumps(call(args.method, json.loads(args.params)), indent=2, ensure_ascii=False))
    elif args.command in ("reload", "restart"):
        call(f"dev.{args.command}")
        time.sleep(3)
        print(json.dumps(wait(), indent=2))


if __name__ == "__main__":
    main()
