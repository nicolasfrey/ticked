# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Where Ticked keeps its files (XDG base directories), decided once."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

APP_DIR = "ticked"
OLD_APP_DIR = "coche"  # the app was called Coche until 03/12/2026


@dataclass(frozen=True)
class AccountPaths:
    database: Path
    files_cache: Path


@dataclass(frozen=True)
class AppPaths:
    config: Path
    data: Path
    cache: Path

    @classmethod
    def from_environment(cls) -> AppPaths:
        home = Path.home()
        return cls(
            config=Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / APP_DIR,
            data=Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / APP_DIR,
            cache=Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / APP_DIR,
        )

    @property
    def settings_file(self) -> Path:
        return self.config / "settings.json"

    @property
    def database(self) -> Path:
        return self.data / "ticked.db"

    @property
    def legacy_token_file(self) -> Path:
        """Plain token cache written by the CLI probe; the desktop app moves it to the keyring."""
        return self.data / "token_cache.json"

    @property
    def files_cache(self) -> Path:
        return self.cache / "files"

    @property
    def accounts_index(self) -> Path:
        return self.config / "accounts.json"

    def account(self, key: str) -> AccountPaths:
        """Each account has its own database and file cache, in a folder named after a hash of its key."""
        folder = hashlib.sha256(key.encode()).hexdigest()[:16]
        return AccountPaths(
            database=self.data / "accounts" / folder / "ticked.db",
            files_cache=self.cache / "accounts" / folder / "files",
        )

    def migrate_from_old_name(self) -> None:
        """Take over ``…/coche`` once (renamed dirs, ``coche.db`` → ``ticked.db``). Call at start-up only."""
        for new in (self.config, self.data, self.cache):
            old = new.parent / OLD_APP_DIR
            if new.exists() or not old.is_dir():
                continue
            old.rename(new)
            for suffix in ("", "-wal", "-shm"):
                legacy_db = new / f"{OLD_APP_DIR}.db{suffix}"
                if legacy_db.exists():
                    legacy_db.rename(new / f"ticked.db{suffix}")

    def make_private(self) -> None:
        """Config, data and cache hold e-mail addresses, tasks and files: owner only, whatever the umask left."""
        for directory in (self.config, self.data, self.cache):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(directory, 0o700)


@lru_cache(maxsize=1)
def default_paths() -> AppPaths:
    return AppPaths.from_environment()
