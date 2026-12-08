"""Launch the local Split-Screen Scientific Evidence & Reproduction Workbench UI.

Usage:
    python app.py
    python app.py --port 8765 --open
"""

from __future__ import annotations

import argparse
import threading
import webbrowser
from pathlib import Path

from veritas.web_workbench import serve_workbench


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch the paper-audit Evidence Inspector Web Workbench")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port number (default: 8765)")
    parser.add_argument("--outputs", type=Path, default=Path("outputs"), help="Directory containing review runs")
    parser.add_argument("--open", action="store_true", help="Open browser automatically on launch")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    serve_workbench(host=args.host, port=args.port, outputs_dir=args.outputs)


if __name__ == "__main__":
    main()
