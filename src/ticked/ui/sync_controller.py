# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs synchronisation off the UI thread: on demand (debounced), periodically, and reports back on the main loop."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from gi.repository import GLib

from ..auth import AuthError, NotSignedIn
from ..ports import ProviderOffline
from ..sync import SyncEngine, SyncReport

log = logging.getLogger(__name__)

PERIOD_SECONDS = 120
DEBOUNCE_MS = 1500


class SyncController:
    def __init__(
        self,
        engine: SyncEngine,
        on_started: Callable[[], None],
        on_finished: Callable[[SyncReport], None],
        on_signed_out: Callable[[str], None],
    ) -> None:
        self.engine = engine
        self._on_started = on_started
        self._on_finished = on_finished
        self._on_signed_out = on_signed_out
        self._running = False
        self._again = False
        self._debounce_id = 0
        self._timer_id = 0
        self._period = PERIOD_SECONDS
        self._last_start = 0.0
        self._stopped = False
        self._after_stop: Callable[[], None] | None = None

    def start(self) -> None:
        if not self._timer_id:
            self._timer_id = GLib.timeout_add_seconds(self._period, self._tick)
        self.sync_now()

    def set_period(self, seconds: int) -> None:
        """Periodic sync interval (shorter while the window is open)."""
        seconds = max(10, int(seconds))
        if seconds == self._period and self._timer_id:
            return
        self._period = seconds
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = GLib.timeout_add_seconds(self._period, self._tick)

    def sync_soon(self, min_gap: float = 10.0) -> None:
        """Sync unless one started less than ``min_gap`` seconds ago (window focus can flicker)."""
        if time.monotonic() - self._last_start >= min_gap:
            self.sync_now()

    def stop(self, then: Callable[[], None] | None = None) -> None:
        """No more syncs; ``then`` runs once a sync in progress is over (to close the account's database safely)."""
        for source in (self._timer_id, self._debounce_id):
            if source:
                GLib.source_remove(source)
        self._timer_id = self._debounce_id = 0
        self._stopped = True
        if self._running:
            self._after_stop = then
        elif then:
            then()

    def _wind_up(self) -> bool:
        """The sync that was running when stop() came is over: nothing to report, only clean up."""
        self._running = False
        then, self._after_stop = self._after_stop, None
        if then:
            then()
        return GLib.SOURCE_REMOVE

    def _tick(self) -> bool:
        self.sync_now()
        return GLib.SOURCE_CONTINUE

    def request(self) -> None:
        """A local edit happened: sync shortly, coalescing bursts of edits."""
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def _debounced(self) -> bool:
        self._debounce_id = 0
        self.sync_now()
        return GLib.SOURCE_REMOVE

    def sync_now(self) -> None:
        if self._stopped:
            return
        if self._running:
            self._again = True
            return
        self._running = True
        self._last_start = time.monotonic()
        self._on_started()
        threading.Thread(target=self._worker, name="ticked-sync", daemon=True).start()

    def _worker(self) -> None:
        try:
            report = self.engine.sync()
        except NotSignedIn as exc:
            GLib.idle_add(self._signed_out, str(exc))
            return
        except AuthError as exc:
            GLib.idle_add(self._signed_out, str(exc))
            return
        except ProviderOffline as exc:  # token refresh without network
            report = SyncReport(offline=True, errors=[str(exc)])
        except Exception as exc:  # a bug, a database error…: not "offline", and keep the trace
            if self._stopped:  # signed out meanwhile: errors from a closing account are expected
                GLib.idle_add(self._wind_up)
                return
            log.exception("sync failed")
            message = f"{type(exc).__name__}: {exc}"
            report = SyncReport(errors=[message], failed=1, problem=message)
        GLib.idle_add(self._finished, report)

    def _signed_out(self, message: str) -> bool:
        if self._stopped:
            return self._wind_up()
        self._running = False
        self._again = False
        self._on_signed_out(message)
        return GLib.SOURCE_REMOVE

    def _finished(self, report: SyncReport) -> bool:
        if self._stopped:
            return self._wind_up()
        self._running = False
        self._on_finished(report)
        if self._again:
            self._again = False
            self.sync_now()
        return GLib.SOURCE_REMOVE
