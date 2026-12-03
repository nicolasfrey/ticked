# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sign-in with MSAL as a public client (no secret), with a persisted token cache."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import msal

from .ports import ProviderOffline

SCOPES = ["Tasks.ReadWrite", "User.Read"]  # offline_access is added by MSAL
# Public client registered for personal Microsoft accounts only (02/12/2026): not a secret, meant to ship in the app.
DEFAULT_CLIENT_ID = "9126e163-9b9e-47fa-9e7d-630104378b44"
DEFAULT_AUTHORITY = "https://login.microsoftonline.com/consumers"


class TokenCacheBackend(Protocol):
    def load(self) -> str | None: ...

    def save(self, data: str) -> None: ...

    def clear(self) -> None: ...


class FileTokenCache:
    """Token cache in a 0600 file (CLI probe)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> str | None:
        return self.path.read_text() if self.path.exists() else None

    def save(self, data: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(data)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


class NotSignedIn(Exception):
    pass


class AuthError(Exception):
    pass


OLD_NAME = "coche"  # the app was called Coche until 03/12/2026


def _app_dir(base: Path) -> Path:
    """``base/ticked``, taking over ``base/coche`` once if it is all there is."""
    new, old = base / "ticked", base / OLD_NAME
    if not new.exists() and old.is_dir():
        try:
            old.rename(new)
            legacy_db = new / f"{OLD_NAME}.db"
            if legacy_db.exists():
                for suffix in ("", "-wal", "-shm"):
                    extra = new / f"{OLD_NAME}.db{suffix}"
                    if extra.exists():
                        extra.rename(new / f"ticked.db{suffix}")
        except OSError:
            return old
    return new


def config_dir() -> Path:
    return _app_dir(Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"))


def data_dir() -> Path:
    return _app_dir(Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"))


def cache_dir() -> Path:
    return _app_dir(Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"))


def load_client_id() -> str:
    """Client ID from ``TICKED_CLIENT_ID``, ``~/.config/ticked/client_id``, or the one shipped with the app."""
    value = os.environ.get("TICKED_CLIENT_ID")
    if not value:
        path = config_dir() / "client_id"
        if path.exists():
            value = path.read_text().strip()
    return value or DEFAULT_CLIENT_ID


def load_authority() -> str:
    """Authority from ``TICKED_AUTHORITY`` or ``~/.config/ticked/authority``.

    The shipped app is registered for personal accounts only, which requires ``.../consumers``
    (``.../common`` is refused with AADSTS9002346).
    """
    value = os.environ.get("TICKED_AUTHORITY")
    if not value:
        path = config_dir() / "authority"
        if path.exists():
            value = path.read_text().strip()
    return value or DEFAULT_AUTHORITY


class Auth:
    """MSAL public client; the token cache lives in a file (probe) or in the GNOME keyring (desktop app)."""

    def __init__(
        self,
        client_id: str,
        cache: Path | TokenCacheBackend,
        authority: str = DEFAULT_AUTHORITY,
    ) -> None:
        self._backend: TokenCacheBackend = FileTokenCache(cache) if isinstance(cache, Path) else cache
        self._cache = msal.SerializableTokenCache()
        stored = self._backend.load()
        if stored:
            self._cache.deserialize(stored)
        self._app = msal.PublicClientApplication(client_id, authority=authority, token_cache=self._cache)

    def _save(self) -> None:
        if self._cache.has_state_changed:
            self._backend.save(self._cache.serialize())
            self._cache.has_state_changed = False

    @staticmethod
    def _check(result: dict | None) -> dict:
        if not result or "access_token" not in result:
            detail = (result or {}).get("error_description") or (result or {}).get("error") or "no token"
            raise AuthError(detail)
        return result

    def account_name(self) -> str | None:
        accounts = self._app.get_accounts()
        return accounts[0].get("username") if accounts else None

    def token(self, force_refresh: bool = False) -> str:
        accounts = self._app.get_accounts()
        if not accounts:
            raise NotSignedIn("not signed in")
        try:
            result = self._app.acquire_token_silent(SCOPES, account=accounts[0], force_refresh=force_refresh)
        except Exception as exc:  # MSAL talks through `requests`: a network failure is "offline", not a bug
            if type(exc).__module__.startswith(("requests", "urllib3")):
                raise ProviderOffline(str(exc)) from exc
            raise
        if not result:
            raise NotSignedIn("session expired, sign in again")
        self._check(result)
        self._save()
        return result["access_token"]

    def sign_in_device_code(self, show: Callable[[str], None]) -> str:
        """Device-code flow: works in a terminal or a container, no local redirect needed."""
        flow = self._app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise AuthError(flow.get("error_description", "device flow refused (enable public client flows)"))
        show(flow["message"])
        result = self._check(self._app.acquire_token_by_device_flow(flow))
        self._save()
        return result.get("id_token_claims", {}).get("preferred_username", "")

    def sign_in_browser(self) -> str:
        """Authorization code + PKCE through the system browser and a loopback redirect (desktop app)."""
        result = self._check(self._app.acquire_token_interactive(SCOPES, prompt="select_account"))
        self._save()
        return result.get("id_token_claims", {}).get("preferred_username", "")

    def sign_out(self) -> None:
        for account in self._app.get_accounts():
            self._app.remove_account(account)
        self._backend.clear()
