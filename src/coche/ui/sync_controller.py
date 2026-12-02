"""Runs synchronisation off the UI thread: on demand (debounced), periodically, and reports back on the main loop."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from gi.repository import GLib

from ..auth import AuthError, NotSignedIn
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

    def start(self) -> None:
        if not self._timer_id:
            self._timer_id = GLib.timeout_add_seconds(PERIOD_SECONDS, self._tick)
        self.sync_now()

    def stop(self) -> None:
        for source in (self._timer_id, self._debounce_id):
            if source:
                GLib.source_remove(source)
        self._timer_id = self._debounce_id = 0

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
        if self._running:
            self._again = True
            return
        self._running = True
        self._on_started()
        threading.Thread(target=self._worker, name="coche-sync", daemon=True).start()

    def _worker(self) -> None:
        try:
            report = self.engine.sync()
        except NotSignedIn as exc:
            GLib.idle_add(self._signed_out, str(exc))
            return
        except AuthError as exc:
            GLib.idle_add(self._signed_out, str(exc))
            return
        except Exception as exc:  # token refresh without network surfaces as a requests error
            log.warning("sync failed: %s", exc)
            report = SyncReport(offline=True, errors=[str(exc)])
        GLib.idle_add(self._finished, report)

    def _signed_out(self, message: str) -> bool:
        self._running = False
        self._again = False
        self._on_signed_out(message)
        return GLib.SOURCE_REMOVE

    def _finished(self, report: SyncReport) -> bool:
        self._running = False
        self._on_finished(report)
        if self._again:
            self._again = False
            self.sync_now()
        return GLib.SOURCE_REMOVE
