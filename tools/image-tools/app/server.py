"""Entry point: `python -m app.server` (what Workbench runs, from tool.json).

Listens on 127.0.0.1:$PORT (default 47654). Stops on SIGTERM / Ctrl+C, Ctrl+Break
(Windows) and POST /api/shutdown.
"""
from __future__ import annotations

import logging
import os
import sys


def main() -> None:
    import uvicorn

    from .main import create_app

    port = int(os.environ.get("PORT") or 47654)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = create_app(port)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False,
                            timeout_graceful_shutdown=3, log_level="info")
    server = uvicorn.Server(config)
    app.state.server = server
    print(f"Image Tools: http://127.0.0.1:{port}/", flush=True)
    server.run()
    sys.exit(0 if server.started else 1)


if __name__ == "__main__":
    main()
