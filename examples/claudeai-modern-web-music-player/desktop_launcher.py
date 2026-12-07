"""Windows desktop launcher for Soundtrack."""
import os
import sys
import threading
from pathlib import Path

import webview
from werkzeug.serving import make_server

APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
USER_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Soundtrack"
USER_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_DIR = USER_DIR / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(APP_DIR))
import app as player_app

player_app.STATIC_DIR = str(APP_DIR / "static")
player_app.DOWNLOAD_DIR = str(DOWNLOAD_DIR)

server = make_server("127.0.0.1", 0, player_app.app, threaded=True)
port = server.server_port
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

try:
    webview.create_window(
        "Soundtrack · 声轨",
        f"http://127.0.0.1:{port}",
        width=1200,
        height=820,
        min_size=(900, 620),
    )
    webview.start()
finally:
    server.shutdown()
