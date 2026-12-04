# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import json

import httpx
import pytest

from ticked.graph import GraphClient, GraphError


class FakeGraph:
    """Records requests and replays canned responses keyed by (method, path)."""

    def __init__(self, routes):
        self.routes = {key: list(value) if isinstance(value, list) else [value] for key, value in routes.items()}
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        self.calls.append(request)
        queue = self.routes.get(key)
        if not queue:
            return httpx.Response(404, json={"error": {"code": "NotFound", "message": str(key)}})
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        return response


def make_client(routes, tokens=None):
    fake = FakeGraph(routes)
    issued = []

    def token(force: bool) -> str:
        issued.append(force)
        return "refreshed" if force else "token"

    sleeps = []
    client = GraphClient(token, transport=httpx.MockTransport(fake), sleep=sleeps.append)
    return client, fake, issued, sleeps


def test_lists_follow_pagination():
    client, fake, _, _ = make_client(
        {
            ("GET", "/v1.0/me/todo/lists"): [
                httpx.Response(
                    200,
                    json={
                        "value": [{"id": "a", "displayName": "Tasks", "wellknownListName": "defaultList"}],
                        "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/todo/lists?$skiptoken=2",
                    },
                ),
                httpx.Response(200, json={"value": [{"id": "b", "displayName": "Shopping"}]}),
            ]
        }
    )
    lists = client.lists()
    assert [item.name for item in lists] == ["Tasks", "Shopping"]
    assert lists[0].wellknown_name == "defaultList"
    assert fake.calls[0].headers["Authorization"] == "Bearer token"


def test_tasks_request_expands_steps():
    client, fake, _, _ = make_client(
        {("GET", "/v1.0/me/todo/lists/L/tasks"): httpx.Response(200, json={"value": [{"id": "t", "title": "x"}]})}
    )
    assert client.tasks("L")[0].title == "x"
    assert fake.calls[0].url.params["$expand"] == "checklistItems"


def test_retry_after_on_429():
    client, fake, _, sleeps = make_client(
        {
            ("GET", "/v1.0/me/todo/lists"): [
                httpx.Response(429, headers={"Retry-After": "3"}, json={"error": {"code": "TooManyRequests"}}),
                httpx.Response(200, json={"value": []}),
            ]
        }
    )
    assert client.lists() == []
    assert sleeps == [3.0]
    assert len(fake.calls) == 2


def test_refreshes_token_once_on_401():
    client, fake, issued, _ = make_client(
        {
            ("GET", "/v1.0/me/todo/lists"): [
                httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}}),
                httpx.Response(200, json={"value": []}),
            ]
        }
    )
    client.lists()
    assert issued == [False, True]
    assert fake.calls[1].headers["Authorization"] == "Bearer refreshed"


def test_second_401_raises():
    client, _, _, _ = make_client(
        {("GET", "/v1.0/me/todo/lists"): httpx.Response(401, json={"error": {"code": "Denied", "message": "no"}})}
    )
    with pytest.raises(GraphError) as info:
        client.lists()
    assert info.value.status == 401 and info.value.code == "Denied"


def test_create_task_sends_payload():
    client, fake, _, _ = make_client(
        {("POST", "/v1.0/me/todo/lists/L/tasks"): httpx.Response(201, json={"id": "new", "title": "Buy bread"})}
    )
    task = client.create_task("L", {"title": "Buy bread"})
    assert task.id == "new"
    assert json.loads(fake.calls[0].content) == {"title": "Buy bread"}


def test_delete_task_accepts_empty_body():
    client, fake, _, _ = make_client({("DELETE", "/v1.0/me/todo/lists/L/tasks/T"): httpx.Response(204)})
    client.delete_task("L", "T")
    assert fake.calls[0].method == "DELETE"


def test_delta_collects_changes_removals_and_link():
    client, _, _, _ = make_client(
        {
            ("GET", "/v1.0/me/todo/lists/L/tasks/delta"): [
                httpx.Response(
                    200,
                    json={
                        "value": [{"id": "t1", "title": "a"}],
                        "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/todo/lists/L/tasks/delta?$skiptoken=x",
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "value": [{"id": "t2", "@removed": {"reason": "deleted"}}],
                        "@odata.deltaLink": "https://graph.microsoft.com/v1.0/me/todo/lists/L/tasks/delta?$deltatoken=y",
                    },
                ),
            ]
        }
    )
    page = client.delta_tasks("L")
    assert [item["id"] for item in page.changed] == ["t1"]
    assert page.removed == ["t2"]
    assert page.delta_link.endswith("$deltatoken=y")


def test_paging_link_outside_graph_is_refused():
    from ticked.graph import GraphClient, GraphError

    client = GraphClient(lambda refresh: "token")
    with pytest.raises(GraphError):
        client._graph_link("https://evil.example/steal")
    assert client._graph_link("https://graph.microsoft.com/v1.0/me/todo/lists?$skiptoken=2")
