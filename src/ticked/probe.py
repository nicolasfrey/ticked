# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feasibility probe: exercise the Graph To Do API from the command line.

    ticked-probe login | logout | whoami
    ticked-probe lists
    ticked-probe tasks LIST [--done]
    ticked-probe add LIST TITLE [--due YYYY-MM-DD] [--remind "YYYY-MM-DD HH:MM"] [--step TEXT ...]
    ticked-probe raw LIST            # full JSON, to look for fields the docs do not list (My Day…)
    ticked-probe delta LIST          # first round, then a second one with the delta link
    ticked-probe sync                # two-way sync into the local cache, then show the Today view
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from .auth import Auth, AuthError, NotSignedIn, data_dir, load_authority, load_client_id
from .graph import GraphClient, GraphError
from .paths import default_paths
from .models import local_due_date, new_task_payload
from .store import Store
from .sync import SyncEngine

LOCAL = ZoneInfo("Europe/Paris")


def _find_list(client: GraphClient, wanted: str) -> str:
    lists = client.lists()
    for todo_list in lists:
        if wanted in (todo_list.id, todo_list.name):
            return todo_list.id
    matches = [item for item in lists if wanted.lower() in item.name.lower()]
    if len(matches) == 1:
        return matches[0].id
    names = ", ".join(item.name for item in lists)
    raise SystemExit(f"list not found or ambiguous: {wanted!r} (lists: {names})")


def _local(moment: datetime | None) -> str:
    return moment.astimezone(LOCAL).strftime("%Y-%m-%d %H:%M") if moment else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ticked-probe")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login")
    sub.add_parser("logout")
    sub.add_parser("whoami")
    sub.add_parser("lists")
    p_tasks = sub.add_parser("tasks")
    p_tasks.add_argument("list")
    p_tasks.add_argument("--done", action="store_true", help="include completed tasks")
    p_add = sub.add_parser("add")
    p_add.add_argument("list")
    p_add.add_argument("title")
    p_add.add_argument("--due", help="YYYY-MM-DD (local day)")
    p_add.add_argument("--remind", help='"YYYY-MM-DD HH:MM" local time')
    p_add.add_argument("--step", action="append", default=[])
    p_raw = sub.add_parser("raw")
    p_raw.add_argument("list")
    p_delta = sub.add_parser("delta")
    p_delta.add_argument("list")
    sub.add_parser("sync")
    args = parser.parse_args(argv)
    default_paths().migrate_from_old_name()

    try:
        auth = Auth(load_client_id(), data_dir() / "token_cache.json", load_authority())
        if args.command == "login":
            name = auth.sign_in_device_code(lambda message: print(message, flush=True))
            print(f"signed in as {name}")
            return 0
        if args.command == "logout":
            auth.sign_out()
            print("signed out")
            return 0
        if args.command == "whoami":
            print(auth.account_name() or "not signed in")
            return 0

        client = GraphClient(lambda force: auth.token(force))
        if args.command == "lists":
            for todo_list in client.lists():
                flags = " (default)" if todo_list.wellknown_name == "defaultList" else ""
                print(f"{todo_list.name}{flags}\t{todo_list.id}")
        elif args.command == "tasks":
            for task in client.tasks(_find_list(client, args.list)):
                if task.done and not args.done:
                    continue
                mark = "x" if task.done else " "
                extras = []
                if task.due:
                    extras.append(f"due {_local(task.due)}")
                if task.reminder_on:
                    extras.append(f"remind {_local(task.reminder)}")
                if task.recurrence:
                    extras.append(f"repeat {task.recurrence.get('pattern', {}).get('type')}")
                if task.steps:
                    extras.append(f"steps {sum(s.checked for s in task.steps)}/{len(task.steps)}")
                print(f"[{mark}] {task.title}" + (f"  ({', '.join(extras)})" if extras else ""))
        elif args.command == "add":
            due = datetime.strptime(args.due, "%Y-%m-%d").replace(tzinfo=LOCAL) if args.due else None
            remind = datetime.strptime(args.remind, "%Y-%m-%d %H:%M").replace(tzinfo=LOCAL) if args.remind else None
            payload = new_task_payload(args.title, due=due, reminder=remind, steps=args.step)
            task = client.create_task(_find_list(client, args.list), payload)
            print(f"created {task.id}: {task.title} due={_local(task.due)} remind={_local(task.reminder)}")
        elif args.command == "raw":
            print(json.dumps(client.raw_tasks(_find_list(client, args.list)), indent=2, ensure_ascii=False))
        elif args.command == "delta":
            list_id = _find_list(client, args.list)
            first = client.delta_tasks(list_id)
            print(f"round 1: {len(first.changed)} changed, {len(first.removed)} removed")
            second = client.delta_tasks(list_id, first.delta_link)
            print(f"round 2: {len(second.changed)} changed, {len(second.removed)} removed")
        elif args.command == "sync":
            import time

            store = Store(data_dir() / "ticked.db")
            engine = SyncEngine(store, client)
            started = time.monotonic()
            report = engine.sync()
            print(f"sync in {time.monotonic() - started:.1f}s: {report}")
            today = store.today(datetime.now(LOCAL), LOCAL)
            print(f"Today: {len(today)} task(s)")
            for list_id, task in today:
                when = local_due_date(task.due, LOCAL)
                remind = f" remind {_local(task.reminder)}" if task.reminder_on else ""
                print(f"  - {task.title}  [{store.list_name(list_id)}] due {when or '-'}{remind}")
        return 0
    except NotSignedIn as exc:
        print(f"{exc} — run: ticked-probe login", file=sys.stderr)
    except (AuthError, GraphError) as exc:
        print(f"error: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
