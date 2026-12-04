# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin Microsoft Graph client for the To Do endpoints."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from .models import Task, TodoList
from .ports import DeltaPage, ProviderError, ProviderOffline

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
MAX_RETRY_AFTER_S = 60.0
TokenProvider = Callable[[bool], str]  # force_refresh -> access token


class GraphError(ProviderError):
    """Microsoft Graph refused a request."""


class GraphClient:
    MAX_RETRIES = 4

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 30.0,
    ) -> None:
        self._token_provider = token_provider
        self._sleep = sleep
        self._http = httpx.Client(base_url=GRAPH_ROOT, transport=transport, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    # --- plumbing -------------------------------------------------------------------------------------

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        refreshed = False
        attempt = 0
        while True:
            headers = {"Authorization": f"Bearer {self._token_provider(refreshed)}"}
            try:
                response = self._http.request(method, url, headers=headers, **kwargs)
            except httpx.TransportError as exc:  # infrastructure detail: the engine only knows ProviderOffline
                raise ProviderOffline(str(exc)) from exc
            if response.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if response.status_code in (429, 503, 504) and attempt < self.MAX_RETRIES:
                attempt += 1
                self._sleep(self._retry_delay(response, attempt))
                continue
            if response.is_error:
                raise self._error(response)
            return response

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        header = response.headers.get("Retry-After")
        if header and header.isdigit():
            return min(float(header), MAX_RETRY_AFTER_S)  # the sync thread must not sleep for hours
        return float(2**attempt)

    @staticmethod
    def _error(response: httpx.Response) -> GraphError:
        try:
            error = response.json().get("error", {})
        except ValueError:
            error = {}
        return GraphError(response.status_code, error.get("code", "unknown"), error.get("message", response.text[:200]))

    @staticmethod
    def _graph_link(link: str) -> str:
        """A paging link from a response: it gets our token, so it must lead back to Graph."""
        if not link.startswith(GRAPH_ROOT + "/"):
            raise GraphError(0, "unexpectedLink", "paging link outside Microsoft Graph")
        return link

    def _json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        response = self._request(method, url, **kwargs)
        return response.json() if response.content else {}

    def _paged(self, url: str, params: dict[str, str] | None = None) -> Iterator[dict[str, Any]]:
        page = self._json("GET", url, params=params)
        while True:
            yield from page.get("value", [])
            next_link = page.get("@odata.nextLink")
            if not next_link:
                return
            page = self._json("GET", self._graph_link(next_link))

    # --- lists ----------------------------------------------------------------------------------------

    def lists(self) -> list[TodoList]:
        return [TodoList.from_graph(item) for item in self._paged("/me/todo/lists")]

    def raw_lists(self) -> list[dict[str, Any]]:
        return list(self._paged("/me/todo/lists"))

    def create_list(self, name: str) -> TodoList:
        return TodoList.from_graph(self._json("POST", "/me/todo/lists", json={"displayName": name}))

    def rename_list(self, list_id: str, name: str) -> TodoList:
        return TodoList.from_graph(self._json("PATCH", f"/me/todo/lists/{list_id}", json={"displayName": name}))

    def delete_list(self, list_id: str) -> None:
        self._request("DELETE", f"/me/todo/lists/{list_id}")

    # --- tasks ----------------------------------------------------------------------------------------

    def raw_tasks(self, list_id: str, *, expand_steps: bool = True) -> list[dict[str, Any]]:
        params = {"$expand": "checklistItems"} if expand_steps else None
        return list(self._paged(f"/me/todo/lists/{list_id}/tasks", params))

    def tasks(self, list_id: str, *, expand_steps: bool = True) -> list[Task]:
        return [Task.from_graph(item) for item in self.raw_tasks(list_id, expand_steps=expand_steps)]

    def create_task_raw(self, list_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", f"/me/todo/lists/{list_id}/tasks", json=payload)

    def create_task(self, list_id: str, payload: dict[str, Any]) -> Task:
        return Task.from_graph(self.create_task_raw(list_id, payload))

    def update_task_raw(self, list_id: str, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self._json("PATCH", f"/me/todo/lists/{list_id}/tasks/{task_id}", json=patch)

    def update_task(self, list_id: str, task_id: str, patch: dict[str, Any]) -> Task:
        return Task.from_graph(self.update_task_raw(list_id, task_id, patch))

    def delete_task(self, list_id: str, task_id: str) -> None:
        self._request("DELETE", f"/me/todo/lists/{list_id}/tasks/{task_id}")

    def complete_task(self, list_id: str, task_id: str) -> Task:
        return self.update_task(list_id, task_id, {"status": "completed"})

    # --- steps ----------------------------------------------------------------------------------------

    def add_step(self, list_id: str, task_id: str, title: str) -> dict[str, Any]:
        url = f"/me/todo/lists/{list_id}/tasks/{task_id}/checklistItems"
        return self._json("POST", url, json={"displayName": title})

    def update_step(self, list_id: str, task_id: str, step_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        url = f"/me/todo/lists/{list_id}/tasks/{task_id}/checklistItems/{step_id}"
        return self._json("PATCH", url, json=patch)

    def check_step(self, list_id: str, task_id: str, step_id: str, checked: bool = True) -> dict[str, Any]:
        return self.update_step(list_id, task_id, step_id, {"isChecked": checked})

    def delete_step(self, list_id: str, task_id: str, step_id: str) -> None:
        self._request("DELETE", f"/me/todo/lists/{list_id}/tasks/{task_id}/checklistItems/{step_id}")

    # --- attachments (online only) -------------------------------------------------------------------

    SMALL_ATTACHMENT = 3 * 1024 * 1024  # above this, Graph wants an upload session

    def attachments(self, list_id: str, task_id: str) -> list[dict[str, Any]]:
        url = f"/me/todo/lists/{list_id}/tasks/{task_id}/attachments"
        return list(self._paged(url, {"$select": "id,name,contentType,size,lastModifiedDateTime"}))

    def download_attachment(self, list_id: str, task_id: str, attachment_id: str) -> bytes:
        url = f"/me/todo/lists/{list_id}/tasks/{task_id}/attachments/{attachment_id}/$value"
        return self._request("GET", url).content

    def add_attachment(
        self, list_id: str, task_id: str, name: str, content: bytes, content_type: str = "application/octet-stream"
    ) -> dict[str, Any]:
        import base64

        base = f"/me/todo/lists/{list_id}/tasks/{task_id}/attachments"
        if len(content) <= self.SMALL_ATTACHMENT:
            body = {
                "@odata.type": "#microsoft.graph.taskFileAttachment",
                "name": name,
                "contentType": content_type,
                "contentBytes": base64.b64encode(content).decode(),
            }
            return self._json("POST", base, json=body)
        # Upload sessions (createUploadSession) answer 404 "UnknownError" on personal accounts (02/12/2026), with or
        # without the token: files above 3 MB are refused here with a clear message instead.
        raise GraphError(413, "attachmentTooLarge", "file larger than 3 MB")

    def delete_attachment(self, list_id: str, task_id: str, attachment_id: str) -> None:
        self._request("DELETE", f"/me/todo/lists/{list_id}/tasks/{task_id}/attachments/{attachment_id}")

    # --- delta ----------------------------------------------------------------------------------------

    def delta_tasks(self, list_id: str, delta_link: str | None = None) -> DeltaPage:
        """Follow a delta round to its end. Pass the previous ``delta_link`` to get only what changed."""
        start = self._graph_link(delta_link) if delta_link else f"/me/todo/lists/{list_id}/tasks/delta"
        page = self._json("GET", start)
        result = DeltaPage()
        while True:
            for item in page.get("value", []):
                if "@removed" in item:
                    result.removed.append(item["id"])
                else:
                    result.changed.append(item)
            if "@odata.nextLink" in page:
                page = self._json("GET", self._graph_link(page["@odata.nextLink"]))
                continue
            result.delta_link = page.get("@odata.deltaLink")
            return result
