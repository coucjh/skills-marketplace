from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urljoin

import httpx

from ..models import SourcePage, SourcePageSummary, SourceType
from .base import Source
from .converters.confluence_xhtml import extract_internal_link_ids, xhtml_to_markdown

_PAGE_SIZE = 100


class ConfluenceSource(Source):
    def __init__(
        self,
        url: str,
        email: str,
        api_token: str,
        *,
        max_concurrent: int = 5,
        timeout_seconds: float = 30.0,
    ) -> None:
        # Accept URLs with or without the /wiki suffix.
        base = url.rstrip("/")
        if base.endswith("/wiki"):
            base = base[: -len("/wiki")]
        self._base_url = base
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            auth=(email, api_token),
            timeout=httpx.Timeout(timeout_seconds),
            headers={"Accept": "application/json"},
        )
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "ConfluenceSource":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def list_pages(
        self,
        spaces: list[str],
        *,
        max_pages: int | None = None,
        on_progress: "Callable[[int], None] | None" = None,
    ) -> list[SourcePageSummary]:
        if not spaces:
            return []
        cql = " AND ".join(
            [
                "(" + " OR ".join(f'space = "{s}"' for s in spaces) + ")",
                "type = page",
            ]
        )
        summaries: list[SourcePageSummary] = []
        start = 0
        while True:
            response = await self._client.get(
                "/wiki/rest/api/content/search",
                params={
                    "cql": cql,
                    "limit": _PAGE_SIZE,
                    "start": start,
                    "expand": "version,space,metadata.labels",
                },
            )
            response.raise_for_status()
            payload = response.json()
            results = payload.get("results", [])
            summaries.extend(self._summary_from_json(item) for item in results)
            if on_progress is not None:
                on_progress(len(summaries))
            if max_pages is not None and len(summaries) >= max_pages:
                return summaries[:max_pages]
            if len(results) < _PAGE_SIZE:
                break
            start += _PAGE_SIZE
        return summaries

    async def get_page(self, page_id: str) -> SourcePage:
        async with self._semaphore:
            response = await self._client.get(
                f"/wiki/rest/api/content/{self._strip_prefix(page_id)}",
                params={
                    "expand": "body.storage,version,space,metadata.labels,ancestors"
                },
            )
            response.raise_for_status()
            return self._page_from_json(response.json())

    async def get_pages_batch(self, page_ids: list[str]) -> list[SourcePage]:
        return await asyncio.gather(*(self.get_page(pid) for pid in page_ids))

    def _summary_from_json(self, item: dict) -> SourcePageSummary:
        space_key = item.get("space", {}).get("key", "")
        return SourcePageSummary(
            id=f"confluence/{space_key}/{item['id']}",
            source_type=SourceType.CONFLUENCE,
            title=item.get("title", ""),
            url=self._page_url(item),
            space=space_key,
            last_modified=_parse_when(item.get("version", {}).get("when")),
            version=item.get("version", {}).get("number", 0),
            labels=_labels(item),
        )

    def _page_from_json(self, item: dict) -> SourcePage:
        space_key = item.get("space", {}).get("key", "")
        xhtml = item.get("body", {}).get("storage", {}).get("value", "")
        ancestors = item.get("ancestors", [])
        parent_id = ancestors[-1]["id"] if ancestors else None
        return SourcePage(
            id=f"confluence/{space_key}/{item['id']}",
            source_type=SourceType.CONFLUENCE,
            title=item.get("title", ""),
            url=self._page_url(item),
            space=space_key,
            body_markdown=xhtml_to_markdown(xhtml),
            last_modified=_parse_when(item.get("version", {}).get("when")),
            version=item.get("version", {}).get("number", 0),
            labels=_labels(item),
            parent_id=parent_id,
            internal_link_ids=extract_internal_link_ids(xhtml),
        )

    def _page_url(self, item: dict) -> str:
        links = item.get("_links", {})
        webui = links.get("webui", "")
        if webui:
            return urljoin(self._base_url + "/wiki/", webui.lstrip("/"))
        return f"{self._base_url}/wiki/pages/viewpage.action?pageId={item['id']}"

    @staticmethod
    def _strip_prefix(page_id: str) -> str:
        # Accept either the composite id ("confluence/<space>/<n>") or a raw
        # numeric id.
        if "/" in page_id:
            return page_id.rsplit("/", 1)[-1]
        return page_id


def _labels(item: dict) -> list[str]:
    return [
        label.get("name", "")
        for label in item.get("metadata", {}).get("labels", {}).get("results", [])
        if label.get("name")
    ]


def _parse_when(value: str | None) -> datetime:
    if not value:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
