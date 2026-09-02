"""Fixtures shared across the persistence test files."""
import io
import logging

import pytest

from app.logging_config import TELEMETRY_LOGGER


@pytest.fixture
def telemetry_stream():
    """The dedicated telemetry logger's raw output. caplog cannot serve here:
    configure_logging() takes that logger off propagation, since its lines are
    parsed as data rather than read as logs."""
    logger = logging.getLogger(TELEMETRY_LOGGER)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield stream
    logger.removeHandler(handler)
    logger.setLevel(previous)
