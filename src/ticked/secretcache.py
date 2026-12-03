# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""MSAL token cache kept in the GNOME keyring (libsecret / Secret Service)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)


class SecretBackend(Protocol):
    def lookup(self) -> str | None: ...

    def store(self, data: str) -> None: ...

    def clear(self) -> None: ...


class LibsecretBackend:
    """The real keyring. A locked or missing keyring must not crash the app: it reads as "no secret"."""

    def __init__(self) -> None:
        import gi

        gi.require_version("Secret", "1")
        from gi.repository import Secret

        self._secret = Secret
        self._schema = Secret.Schema.new(
            "io.github.nicolasfrey.Ticked.TokenCache",
            Secret.SchemaFlags.NONE,
            {"purpose": Secret.SchemaAttributeType.STRING},
        )
        self._attrs = {"purpose": "msal-token-cache"}

    def lookup(self) -> str | None:
        try:
            return self._secret.password_lookup_sync(self._schema, self._attrs, None)
        except Exception as exc:  # GLib.Error: keyring locked, no Secret Service…
            log.warning("keyring unavailable: %s", exc)
            return None

    def store(self, data: str) -> None:
        self._secret.password_store_sync(
            self._schema, self._attrs, self._secret.COLLECTION_DEFAULT, "Ticked — Microsoft sign-in", data, None
        )

    def clear(self) -> None:
        try:
            self._secret.password_clear_sync(self._schema, self._attrs, None)
        except Exception as exc:
            log.warning("could not clear the keyring entry: %s", exc)


class SecretTokenCache:
    def __init__(self, legacy_file: Path | None = None, backend: SecretBackend | None = None) -> None:
        """``legacy_file``: plain cache written by the CLI probe, imported once then deleted (a sign-out must stick
        and the refresh token must not stay in clear on disk)."""
        self._legacy = legacy_file
        self._backend = backend or LibsecretBackend()

    def load(self) -> str | None:
        value = self._backend.lookup()
        if value is None and self._legacy and self._legacy.exists():
            value = self._legacy.read_text()
            try:
                self.save(value)
            except Exception as exc:  # keyring locked or missing: keep the file until it can move there
                log.warning("could not move the sign-in to the keyring: %s", exc)
                return value
        if value is not None and self._legacy:
            self._legacy.unlink(missing_ok=True)
        return value

    def save(self, data: str) -> None:
        self._backend.store(data)

    def clear(self) -> None:
        self._backend.clear()
        if self._legacy:
            self._legacy.unlink(missing_ok=True)
