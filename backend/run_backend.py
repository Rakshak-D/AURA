"""Start AURA: ``python backend/run_backend.py`` from anywhere."""

import argparse
import json
import socket
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402

from backend.app.config import config  # noqa: E402
from backend.app.database import init_db  # noqa: E402
from backend.app.upgrade import UpgradeError  # noqa: E402


def who_answers(host: str, port: int) -> str | None:
    """What already uses this port: "aura", "something else", or nothing."""
    try:
        socket.create_connection((host, port), timeout=1).close()
    except OSError:
        return None
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/ready", timeout=3) as answer:
            return "aura" if "reminders" in json.load(answer) else "something else"
    except (OSError, ValueError, TypeError):
        return "something else"


def main() -> None:
    parser = argparse.ArgumentParser(description="Start AURA on this computer.")
    parser.add_argument("--open", action="store_true", help="open AURA in the browser once it is up")
    arguments = parser.parse_args()
    here = "127.0.0.1" if config.host in ("0.0.0.0", "::") else config.host
    address = f"http://{here}:{config.port}/"
    answering = who_answers(here, config.port)
    if answering == "aura":
        print(f"\nAura is already running at {address}\n")
        if arguments.open:
            webbrowser.open(address)
        return
    if answering:
        sys.exit(f"\nAura did not start.\nAnother program is using port {config.port}. Close it, or choose another port with PORT=8010 in a file named .env.\n")
    config.init_dirs()
    config.setup_logging()
    try:
        init_db()
    except UpgradeError as problem:
        sys.exit(f"\nAura did not start.\n{problem}\n")
    if arguments.open:
        threading.Timer(2.5, webbrowser.open, [address]).start()
    uvicorn.run(
        "backend.app.main:app",
        host=config.host,
        port=config.port,
        reload=config.reload,
        log_level=config.log_level.lower(),
        # Python on Windows can wait forever for a connection that a browser reset.
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
