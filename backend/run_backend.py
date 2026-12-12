"""Start AURA: ``python backend/run_backend.py`` from anywhere."""

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402

from backend.app.config import config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Start AURA on this computer.")
    parser.add_argument("--open", action="store_true", help="open AURA in the browser once it is up")
    if parser.parse_args().open:
        host = "127.0.0.1" if config.host in ("0.0.0.0", "::") else config.host
        threading.Timer(2.5, webbrowser.open, [f"http://{host}:{config.port}/"]).start()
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
