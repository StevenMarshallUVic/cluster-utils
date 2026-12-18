from __future__ import annotations

import logging
import sys
from functools import cache
from logging import Formatter, Handler, Logger, StreamHandler
from logging.handlers import MemoryHandler

from cluster_utils import IS_DEV_ENVIRONMENT

DEV_LOG_LEVEL = logging.DEBUG
PROD_LOG_LEVEL = logging.DEBUG  # TODO: Change back to INFO once debug complete
DEFAULT_LOG_LEVEL = DEV_LOG_LEVEL if IS_DEV_ENVIRONMENT else PROD_LOG_LEVEL


@cache
def get_logging_manager() -> _LoggingManager:
    """Get the logging manager for this project."""
    return _LoggingManager()


class _LoggingManager:
    """Manages the handlers and log levels for loggers."""

    _root_logger: Logger
    _memory_handler: MemoryHandler | None = None
    _formatter: Formatter = Formatter(logging.BASIC_FORMAT)

    def __init__(self):
        logging.basicConfig(
            level=DEFAULT_LOG_LEVEL,
            format=logging.BASIC_FORMAT,
        )
        self._root_logger = logging.getLogger()
        self.buffer_all_logging()

    def set_root_log_level(self, level: int | str) -> None:
        """Set the logging level of the root logger.

        Parameters
        ----------
        level
            Logging level threshold to set for the root logger.
        """

        self._root_logger.setLevel(level)

    def buffer_all_logging(self) -> None:
        """Store all future log messages in a buffer.

        To later flush these buffered log messages,
        see `redirect_all_logging_to_handler`
        and `redirect_errors_to_handler`.

        Notes
        -----
        This method removes all handlers from the root logger and replaces
        them with a memory handler that flushes to stderr when an error occurs.
        """

        # Rebuild fresh memory handler
        old_memory_handler = self._memory_handler
        if old_memory_handler is not None:
            self._flush_and_close_handler(old_memory_handler)

        new_memory_handler = self._build_memory_handler()

        # Set new memory handler as root logger's only handler
        self._root_logger.addHandler(new_memory_handler)
        for handler in self._root_logger.handlers:
            if handler != new_memory_handler:
                self._root_logger.removeHandler(handler)

        self._memory_handler = new_memory_handler

    def redirect_all_logging_to_handler(self, handler: Handler) -> None:
        """Redirect all buffered log messages to flush to the specified handler,
        and use this handler for all future log messages.

        Parameters
        ----------
        handler
            Handler to write logs to.
        """

        # Use preconfigured formatter
        handler.formatter = self._formatter

        # Add new handler to root logger
        self._root_logger.addHandler(handler)

        # Flush buffered log messages to handler
        if self._memory_handler is not None:
            self._memory_handler.setTarget(handler)
            self._flush_and_close_handler(self._memory_handler)
            for h in self._root_logger.handlers:
                if h != handler:
                    self._root_logger.removeHandler(h)
            self._memory_handler = None

    def _flush_and_close_handler(self, handler: Handler) -> None:
        """Flush and close a handler."""

        handler.flush()
        handler.close()

    def _build_memory_handler(self) -> MemoryHandler:
        """Create memory handler for storing log messages until logging can
        be redirected.
        """

        memory_handler = MemoryHandler(
            capacity=10000,
            flushLevel=logging.ERROR,
            target=self._build_stderr_stream_handler(),
        )
        memory_handler.formatter = self._formatter
        return memory_handler

    def _build_stderr_stream_handler(self) -> StreamHandler:
        """Build StreamHandler for writing to stderr with proper formatting."""

        stream_handler = StreamHandler(stream=sys.stderr)
        stream_handler.formatter = self._formatter
        return stream_handler
