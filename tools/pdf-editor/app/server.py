"""Entry point: `python -m app.server` (what Workbench runs, from tool.json).

Listens on 127.0.0.1:$PORT (default 47653). Stops cleanly on SIGTERM / Ctrl+C,
Ctrl+Break (Windows) and POST /api/shutdown; the PDF worker processes stop with it.

The worker pool uses "spawn": workers re-import this module as __mp_main__, so nothing
here may run at import time (the app is imported inside main()).
"""
from __future__ import annotations

import logging
import os
import sys


def main() -> None:
    import uvicorn

    from .main import app

    port = int(os.environ.get("PORT") or 47653)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False,
                            timeout_graceful_shutdown=3, log_level="info")
    server = uvicorn.Server(config)
    app.state.server = server            # for POST /api/shutdown
    print(f"PDF Editor: http://127.0.0.1:{port}/", flush=True)
    server.run()                          # handles SIGINT, SIGTERM and (Windows) SIGBREAK
    sys.exit(0 if server.started else 1)


if __name__ == "__main__":
    main()
