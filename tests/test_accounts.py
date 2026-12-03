# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
from zoneinfo import ZoneInfo

from fake_server import FakeTodoServer

from ticked.accounts import AccountIndex, AccountRegistry, AccountSession, adopt_single_account
from ticked.auth import SignedInAccount
from ticked.paths import AppPaths
from ticked.store import Store
from ticked.sync import SyncEngine
from ticked.tasks import TaskService

PERSO = SignedInAccount("perso.9188040d", "me@outlook.fr")
PRO = SignedInAccount("pro.tenant", "me@company.example")


def make_paths(tmp_path):
    return AppPaths(config=tmp_path / "config", data=tmp_path / "data", cache=tmp_path / "cache")


def factory_for(paths, servers):
    def build(account):
        server = servers.setdefault(account.key, FakeTodoServer())
        if not server.lists_:
            server.add_list(f"Tasks of {account.username}")
        account_paths = paths.account(account.key)
        account_paths.database.parent.mkdir(parents=True, exist_ok=True)
        store = Store(account_paths.database)
        engine = SyncEngine(store, server)
        tasks = TaskService(engine, store, None, account_paths.files_cache, ZoneInfo("Europe/Paris"))
        return AccountSession(
            account.key, account.username, store, engine, tasks, account_paths.database, account_paths.files_cache
        )

    return build


def test_each_account_has_its_own_data_and_one_is_shown(tmp_path):
    paths, servers = make_paths(tmp_path), {}
    registry = AccountRegistry(AccountIndex.load(paths.accounts_index), factory_for(paths, servers))
    perso = registry.add(PERSO)
    pro = registry.add(PRO)
    for session in registry:
        session.engine.sync()
    assert registry.current.key == PRO.key  # the account just added is shown
    assert [item.name for item in perso.tasks.lists()] == ["Tasks of me@outlook.fr"]
    assert [item.name for item in pro.tasks.lists()] == ["Tasks of me@company.example"]
    assert perso.database != pro.database
    registry.select(PERSO.key)
    reopened = AccountRegistry(AccountIndex.load(paths.accounts_index), factory_for(paths, servers))
    assert reopened.current.key == PERSO.key and len(reopened) == 2  # remembered across restarts


def test_signing_out_one_account_erases_only_its_data(tmp_path):
    paths, servers = make_paths(tmp_path), {}
    registry = AccountRegistry(AccountIndex.load(paths.accounts_index), factory_for(paths, servers))
    perso, pro = registry.add(PERSO), registry.add(PRO)
    for session in registry:
        session.engine.sync()
    registry.remove(PRO.key)
    assert not pro.database.exists() and perso.database.exists()
    assert registry.current.key == PERSO.key and len(registry) == 1
    assert [item.name for item in perso.tasks.lists()] == ["Tasks of me@outlook.fr"]


def test_old_single_database_is_adopted_by_the_first_account(tmp_path):
    paths = make_paths(tmp_path)
    paths.data.mkdir(parents=True)
    paths.database.write_text("old db")
    index = AccountIndex.load(paths.accounts_index)
    adopt_single_account(paths, index, [PERSO])
    assert paths.account(PERSO.key).database.read_text() == "old db" and not paths.database.exists()
    assert AccountIndex.load(paths.accounts_index).current == PERSO.key
    adopt_single_account(paths, AccountIndex.load(paths.accounts_index), [PERSO])  # idempotent


def test_index_of_an_unexpected_shape_reads_as_empty(tmp_path):
    path = tmp_path / "accounts.json"
    for content in ('["a"]', '{"accounts": [{"username": "x"}]}', '{"accounts": 3}'):
        path.write_text(content)
        assert AccountIndex.load(path).accounts == []
    path.write_text('{"current": "gone", "accounts": [{"key": "k", "username": "u"}]}')
    assert AccountIndex.load(path).current is None


def test_index_file_is_private(tmp_path):
    index = AccountIndex(tmp_path / "accounts.json")
    index.add(SignedInAccount("k", "u@example.com"))
    assert (tmp_path / "accounts.json").stat().st_mode & 0o777 == 0o600


def test_legacy_token_kept_when_the_keyring_refuses(tmp_path):
    from ticked.secretcache import SecretTokenCache

    class Locked:
        def lookup(self):
            return None

        def store(self, data):
            raise RuntimeError("keyring locked")

        def clear(self):
            pass

    legacy = tmp_path / "token_cache.json"
    legacy.write_text("{}")
    assert SecretTokenCache(legacy, Locked()).load() == "{}"
    assert legacy.exists()  # moved later, once the keyring works
