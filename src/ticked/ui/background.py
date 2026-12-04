# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run blocking work (network) off the GTK thread and come back on the main loop."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TypeVar

from gi.repository import GLib

from ..ports import ProviderError, ProviderOffline

T = TypeVar("T")
log = logging.getLogger(__name__)


def idle(callback: Callable[[], object]) -> None:
    """Call ``callback`` once on the GTK main loop."""

    def run() -> bool:
        callback()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(run)


def describe_error(exc: BaseException) -> str:
    """A short, human message for a failed online operation."""
    if isinstance(exc, ProviderOffline):
        return "offline"
    if isinstance(exc, ProviderError):
        return exc.message or exc.code
    return str(exc)


def run_in_background(
    work: Callable[[], T],
    on_done: Callable[[T], object],
    on_error: Callable[[BaseException], object],
) -> None:
    """``work`` in a thread; ``on_done(result)`` or ``on_error(exception)`` back on the main loop."""

    def worker() -> None:
        try:
            result = work()
        except Exception as exc:  # reported to the caller, never lost
            if not isinstance(exc, (ProviderError, ProviderOffline)):
                log.exception("background work failed")
            error = exc  # `exc` is unbound once the except block ends
            idle(lambda: on_error(error))
            return
        idle(lambda: on_done(result))

    threading.Thread(target=worker, daemon=True).start()
