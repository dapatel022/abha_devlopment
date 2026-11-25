"""Logging for the API and worker processes.

Uvicorn configures only its own loggers, so without this the ``app.*`` loggers had
no handler: access lines (INFO) were dropped, and warnings went through Python's
last-resort handler with no timestamp (round-2 review). One timestamped line per
record; values never appear because callers only log ids and describe_exception().
"""

from __future__ import annotations

import logging
import sys

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_MARK = "_order_network_handler"


def configure_logging(level: int = logging.INFO) -> None:
    quiet_libraries()
    logger = logging.getLogger("app")
    if any(getattr(h, _MARK, False) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_FORMAT))
    setattr(handler, _MARK, True)
    logger.addHandler(handler)
    logger.setLevel(level)


#: Libraries that log request URLs at INFO. A webhook URL is member configuration and may carry a receiver's own token
#: in its path or query; the live check of plan 04A found httpx writing every one into the worker log.
_URL_LOGGING_LIBRARIES = ("httpx", "httpcore", "urllib3")


def quiet_libraries() -> None:
    """Library loggers that print URLs or payloads stay at WARNING, whatever the root level is."""
    for name in _URL_LOGGING_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)
