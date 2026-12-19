"""Entry point: `python -m app.server` (what Workbench runs, from tool.json).

Listens on 127.0.0.1:$PORT (default 47651). Stops cleanly on SIGTERM / Ctrl+C,
Ctrl+Break (Windows) and POST /api/shutdown; an Ollama server it started is stopped too.
"""
from __future__ import annotations

import logging
import os
import sys


def main() -> None:
    import uvicorn

    from .main import app

    port = int(os.environ.get("PORT") or 47651)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False,
                            timeout_graceful_shutdown=3, log_level="info")
    server = uvicorn.Server(config)
    app.state.server = server            # for POST /api/shutdown
    print(f"Doc Chat: http://127.0.0.1:{port}/", flush=True)
    server.run()                          # handles SIGINT, SIGTERM and (Windows) SIGBREAK
    sys.exit(0 if server.started else 1)


if __name__ == "__main__":
    main()
