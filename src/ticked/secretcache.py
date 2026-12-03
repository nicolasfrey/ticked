# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""MSAL token cache kept in the GNOME keyring (libsecret / Secret Service)."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Secret", "1")
from gi.repository import Secret  # noqa: E402

_SCHEMA = Secret.Schema.new(
    "io.github.nicolasfrey.Ticked.TokenCache",
    Secret.SchemaFlags.NONE,
    {"purpose": Secret.SchemaAttributeType.STRING},
)
_ATTRS = {"purpose": "msal-token-cache"}


class SecretTokenCache:
    def __init__(self, legacy_file: Path | None = None) -> None:
        """``legacy_file``: a 0600 cache written by the CLI probe, imported once so no new sign-in is needed."""
        self._legacy = legacy_file

    def load(self) -> str | None:
        value = Secret.password_lookup_sync(_SCHEMA, _ATTRS, None)
        if value is None and self._legacy and self._legacy.exists():
            value = self._legacy.read_text()
            self.save(value)
        return value

    def save(self, data: str) -> None:
        Secret.password_store_sync(_SCHEMA, _ATTRS, Secret.COLLECTION_DEFAULT, "Ticked — Microsoft sign-in", data, None)

    def clear(self) -> None:
        Secret.password_clear_sync(_SCHEMA, _ATTRS, None)
