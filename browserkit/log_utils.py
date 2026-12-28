"""Best-effort exception logging helper (replaces silent pass/continue swallows)."""
import logging
import sys

logger = logging.getLogger("browserkit")


def ignore(where, what="best-effort step"):
    """Record a suppressed exception at debug level without changing control flow."""
    exc = sys.exc_info()[0]
    logger.debug("%s: ignored %s (%s)", where, what, getattr(exc, "__name__", exc), exc_info=True)
