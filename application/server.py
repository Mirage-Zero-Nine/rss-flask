"""One production WSGI process for the read-only RSS gateway."""

from __future__ import annotations

import logging
import signal

from waitress.server import create_server


def _stop(_signum, _frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    from utils.logging_config import configure_logging

    configure_logging()
    # Import wiring only in the executable entry point, after logging is ready.
    from application.factory import create_app

    signal.signal(signal.SIGTERM, _stop)
    app = create_app()
    server = None
    try:
        server = create_server(
            app, listen="0.0.0.0:5000", threads=4, connection_limit=64,
            channel_timeout=120, max_request_header_size=32768,
            max_request_body_size=1048576, expose_tracebacks=False,
            clear_untrusted_proxy_headers=True,
        )
        logging.info("Production RSS gateway ready on port 5000")
        server.run()
    except KeyboardInterrupt:
        logging.info("Stopping RSS gateway")
    finally:
        if server is not None:
            server.close()
            server.task_dispatcher.shutdown(timeout=30)


if __name__ == "__main__":
    main()
