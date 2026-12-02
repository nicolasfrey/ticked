"""Sign-in with MSAL as a public client (no secret), with a persisted token cache."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import msal

SCOPES = ["Tasks.ReadWrite", "User.Read"]  # offline_access is added by MSAL
DEFAULT_AUTHORITY = "https://login.microsoftonline.com/common"


class NotSignedIn(Exception):
    pass


class AuthError(Exception):
    pass


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "coche"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "coche"


def load_client_id() -> str:
    """Client ID from ``COCHE_CLIENT_ID`` or ``~/.config/coche/client_id`` (until it is baked into the app)."""
    value = os.environ.get("COCHE_CLIENT_ID")
    if not value:
        path = config_dir() / "client_id"
        if path.exists():
            value = path.read_text().strip()
    if not value:
        raise AuthError("no client ID: set COCHE_CLIENT_ID or write it to ~/.config/coche/client_id")
    return value


def load_authority() -> str:
    """Authority from ``COCHE_AUTHORITY`` or ``~/.config/coche/authority``.

    An app registered for personal accounts only must use ``.../consumers``; ``.../common`` is refused (AADSTS9002346).
    """
    value = os.environ.get("COCHE_AUTHORITY")
    if not value:
        path = config_dir() / "authority"
        if path.exists():
            value = path.read_text().strip()
    return value or DEFAULT_AUTHORITY


class Auth:
    """Token cache stored in a 0600 file for the probe; the desktop app will move it to libsecret."""

    def __init__(self, client_id: str, cache_path: Path, authority: str = DEFAULT_AUTHORITY) -> None:
        self._cache_path = cache_path
        self._cache = msal.SerializableTokenCache()
        if cache_path.exists():
            self._cache.deserialize(cache_path.read_text())
        self._app = msal.PublicClientApplication(client_id, authority=authority, token_cache=self._cache)

    def _save(self) -> None:
        if not self._cache.has_state_changed:
            return
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._cache_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(self._cache.serialize())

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
        result = self._app.acquire_token_silent(SCOPES, account=accounts[0], force_refresh=force_refresh)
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
        self._save()
