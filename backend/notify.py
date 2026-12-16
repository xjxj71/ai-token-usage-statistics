"""Application-level notifications.

The backend runs inside the tray process, where ``tray_app._notify`` shows a
Windows balloon. Anything that needs to reach the user (quota alerts, …) calls
:func:`notify`; without a tray (dev server, tests) the message is only logged.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

Notifier = Callable[[str, str], None]

_notifier: Notifier | None = None


def set_notifier(fn: Notifier | None) -> None:
    global _notifier
    _notifier = fn


def notify(title: str, message: str) -> bool:
    """Deliver a notification. Returns True when a notifier handled it."""
    if _notifier is not None:
        try:
            _notifier(title, message)
            return True
        except Exception:
            logger.warning("Notifier failed for %r", title, exc_info=True)
    logger.info("通知（未接入托盘）：%s — %s", title, message)
    return False
