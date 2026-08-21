"""Root logging configuration.

Without this, every `logger.info`/`logger.debug` call in the app falls
through to `logging.lastResort` (WARNING, no formatting, easy to miss in a
terminal). `configure_logging()` attaches a single formatted handler to the
root logger so all app loggers (which propagate by default) become visible,
without touching uvicorn's own logger configuration.
"""
import logging
import os

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# The §15 per-request record (services/request_telemetry.py) writes one JSON
# line here. A batch harness parses those lines, so they carry the message and
# nothing else — no timestamp, no level, no logger name.
TELEMETRY_LOGGER = "sonora.telemetry"


def configure_logging() -> None:
    """Attach a formatted stream handler to the root logger at LOG_LEVEL
    (env var, default INFO). Additive: does not touch uvicorn.access /
    uvicorn.error, which configure themselves independently.
    """
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(level=level, format=_LOG_FORMAT)

    telemetry = logging.getLogger(TELEMETRY_LOGGER)
    if not telemetry.handlers:
        # Guarded because a second call would double every JSON line, which
        # silently doubles every count the harness aggregates.
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        telemetry.addHandler(handler)
    telemetry.setLevel(logging.INFO)
    telemetry.propagate = False
