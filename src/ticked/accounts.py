# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Several Microsoft accounts: who is signed in, which one is shown, and one session (cache + sync) per account."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .auth import SignedInAccount
from .graph import GraphClient
from .paths import AppPaths
from .store import Store
from .sync import SyncEngine
from .tasks import TaskService


@dataclass
class AccountSession:
    """Everything that belongs to one account. Nothing in here is shared with another account."""

    key: str
    username: str
    store: Store
    engine: SyncEngine
    tasks: TaskService
    database: Path
    files_cache: Path

    def close(self) -> None:
        self.store.close()
        close_client = getattr(self.engine.client, "close", None)
        if close_client:
            close_client()  # the HTTP connection pool

    def erase(self) -> None:
        """Delete this account's local copy (database and cached files) from the disk."""
        for suffix in ("", "-wal", "-shm"):
            self.database.with_name(self.database.name + suffix).unlink(missing_ok=True)
        shutil.rmtree(self.files_cache, ignore_errors=True)


@dataclass
class AccountIndex:
    """``accounts.json``: the accounts known to Ticked, in the order they were added, and the one shown."""

    path: Path
    accounts: list[SignedInAccount] = field(default_factory=list)
    current: str | None = None

    @classmethod
    def load(cls, path: Path) -> AccountIndex:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return cls(path)
        try:
            accounts = [SignedInAccount(str(item["key"]), str(item.get("username", ""))) for item in data["accounts"]]
        except (KeyError, TypeError, AttributeError):  # not the shape we write: as if there were no file
            return cls(path)
        current = data.get("current")
        return cls(path, accounts, current if any(a.key == current for a in accounts) else None)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        payload = {"current": self.current, "accounts": [{"key": a.key, "username": a.username} for a in self.accounts]}
        temporary.write_text(json.dumps(payload, indent=2))
        os.chmod(temporary, 0o600)  # e-mail addresses: owner only
        os.replace(temporary, self.path)

    def add(self, account: SignedInAccount) -> None:
        if all(item.key != account.key for item in self.accounts):
            self.accounts.append(account)
        self.current = account.key
        self.save()

    def remove(self, key: str) -> None:
        self.accounts = [item for item in self.accounts if item.key != key]
        if self.current == key:
            self.current = self.accounts[0].key if self.accounts else None
        self.save()

    def select(self, key: str) -> None:
        if any(item.key == key for item in self.accounts):
            self.current = key
            self.save()


SessionFactory = Callable[[SignedInAccount], AccountSession]


def default_session_factory(
    paths: AppPaths, token_source: Callable[[str], Callable[[bool], str]], zone: ZoneInfo
) -> SessionFactory:
    """Wire one account: its own SQLite file, Graph client (with its own token) and sync engine."""

    def build(account: SignedInAccount) -> AccountSession:
        account_paths = paths.account(account.key)
        store = Store(account_paths.database)
        client = GraphClient(token_source(account.key))
        engine = SyncEngine(store, client)
        tasks = TaskService(engine, store, client, account_paths.files_cache, zone)
        return AccountSession(
            account.key, account.username, store, engine, tasks, account_paths.database, account_paths.files_cache
        )

    return build


class AccountRegistry:
    """The open sessions, keyed by account, plus which one the window shows."""

    def __init__(self, index: AccountIndex, factory: SessionFactory) -> None:
        self._index = index
        self._factory = factory
        self._sessions: dict[str, AccountSession] = {}
        for account in index.accounts:
            self._sessions[account.key] = factory(account)

    def __iter__(self) -> Iterator[AccountSession]:
        return iter(self._sessions.values())

    def __len__(self) -> int:
        return len(self._sessions)

    def get(self, key: str) -> AccountSession | None:
        return self._sessions.get(key)

    @property
    def current(self) -> AccountSession | None:
        key = self._index.current
        return self._sessions.get(key) if key else next(iter(self._sessions.values()), None)

    def select(self, key: str) -> AccountSession | None:
        self._index.select(key)
        return self.current

    def add(self, account: SignedInAccount) -> AccountSession:
        """A new sign-in (or the same account again): open its session and show it."""
        session = self._sessions.get(account.key)
        if session is None:
            session = self._factory(account)
            self._sessions[account.key] = session
        self._index.add(account)
        return session

    def detach(self, key: str) -> AccountSession | None:
        """Sign-out of one account: it is no longer listed; the caller closes and erases it once its sync is over."""
        session = self._sessions.pop(key, None)
        self._index.remove(key)
        return session

    def remove(self, key: str) -> None:
        """Detach, close and erase at once (when nothing can be using the session)."""
        session = self.detach(key)
        if session is not None:
            session.close()
            session.erase()


def adopt_single_account(paths: AppPaths, index: AccountIndex, signed_in: list[SignedInAccount]) -> None:
    """First start of a multi-account version: register the accounts MSAL already knows, and move the old
    single database (``ticked.db``) into the first account's folder, so nothing is downloaded again."""
    if index.accounts or not signed_in:
        return
    first = signed_in[0]
    legacy = paths.database
    target = paths.account(first.key).database
    if legacy.exists() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for suffix in ("", "-wal", "-shm"):
            source = legacy.with_name(legacy.name + suffix)
            if source.exists():
                source.rename(target.with_name(target.name + suffix))
    for account in signed_in:
        index.accounts.append(account)
    index.current = first.key
    index.save()
