"""Root logging configuration.

Without it, app `logger.info`/`logger.debug` calls fall through to
`logging.lastResort` (WARNING, unformatted) and are easy to miss.
"""
import logging
import os

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# The per-request record writes one JSON line here; parsers need the message
# alone, so this logger carries no timestamp, level or name.
TELEMETRY_LOGGER = "sonora.telemetry"


def configure_logging() -> None:
    """Attach a formatted root handler at LOG_LEVEL (env var, default INFO).

    Additive: uvicorn.access / uvicorn.error configure themselves.
    """
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(level=level, format=_LOG_FORMAT)

    # httpx/httpcore log request URLs (incl. api_key query params) at INFO/DEBUG.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    telemetry = logging.getLogger(TELEMETRY_LOGGER)
    if not telemetry.handlers:
        # Guarded: a second call would double every JSON line, and so every
        # count the harness aggregates.
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        telemetry.addHandler(handler)
    telemetry.setLevel(logging.INFO)
    telemetry.propagate = False
