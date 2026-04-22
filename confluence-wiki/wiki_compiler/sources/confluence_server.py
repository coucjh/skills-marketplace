"""Confluence Server / Data Center source adapter.

Uses the bundled sync `ConfluenceServerClient` (private `_server_client.py`,
adapted from the internal data-fetch integration) behind our async `Source`
interface. Discovery walks a page tree from configured root page IDs instead
of listing by space, which matches how the bank's Confluence tends to be
structured.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urljoin

from ..models import SourcePage, SourcePageSummary, SourceType
from ._server_client import ConfluenceServerClient
from .base import Source
from .converters.confluence_xhtml import extract_internal_link_ids, xhtml_to_markdown

_TREE_WALK_DELAY = 0.2  # seconds between page fetches during tree walk


class ConfluenceServerSource(Source):
    def __init__(
        self,
        url: str,
        bearer_token: str,
        *,
        root_page_ids: list[str],
        ssl_verify: bool | str = True,
        max_depth: int | None = None,
    ) -> None:
        self._base_url = url.rstrip("/")
        self._root_page_ids = list(root_page_ids)
        self._max_depth = max_depth
        self._client = ConfluenceServerClient(
            base_url=self._base_url,
            bearer_token=bearer_token,
            ssl_verify=ssl_verify,
        )

    async def close(self) -> None:
        # The sync `requests.Session` closes itself on garbage collection;
        # nothing to await here but we keep the method for symmetry.
        return None

    async def __aenter__(self) -> "ConfluenceServerSource":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def list_pages(
        self,
        spaces: list[str] | None = None,
        *,
        max_pages: int | None = None,
        on_progress: "Callable[[int], None] | None" = None,
    ) -> list[SourcePageSummary]:
        """Walk the page tree from each configured root_page_id.

        The `spaces` arg is accepted for Source-interface compatibility but
        ignored — this adapter discovers via tree traversal, not space filter.
        """
        if not self._root_page_ids:
            return []

        summaries: list[SourcePageSummary] = []
        seen_ids: set[str] = set()

        for root_id in self._root_page_ids:
            await self._walk(
                root_id,
                _depth=0,
                summaries=summaries,
                seen_ids=seen_ids,
                max_pages=max_pages,
                on_progress=on_progress,
            )
            if max_pages is not None and len(summaries) >= max_pages:
                return summaries[:max_pages]

        return summaries

    async def get_page(self, page_id: str) -> SourcePage:
        page_id = self._strip_prefix(page_id)
        raw = await asyncio.to_thread(self._client.get_page, page_id)
        return self._page_from_json(raw)

    async def get_pages_batch(self, page_ids: list[str]) -> list[SourcePage]:
        # Server/DC instances tend to be rate-limit sensitive; fetch serially.
        pages: list[SourcePage] = []
        for pid in page_ids:
            pages.append(await self.get_page(pid))
        return pages

    # ------------------------------------------------------------------ #
    # Tree walk                                                           #
    # ------------------------------------------------------------------ #

    async def _walk(
        self,
        page_id: str,
        *,
        _depth: int,
        summaries: list[SourcePageSummary],
        seen_ids: set[str],
        max_pages: int | None,
        on_progress: "Callable[[int], None] | None",
    ) -> None:
        if page_id in seen_ids:
            return
        if max_pages is not None and len(summaries) >= max_pages:
            return

        try:
            raw = await asyncio.to_thread(self._client.get_page, page_id)
        except Exception:
            # Bad page id / fetch failure — skip; don't let a single bad page
            # abort the whole walk.
            return

        seen_ids.add(page_id)
        summaries.append(self._summary_from_json(raw))
        if on_progress is not None:
            on_progress(len(summaries))

        if self._max_depth is not None and _depth >= self._max_depth:
            return
        if max_pages is not None and len(summaries) >= max_pages:
            return

        try:
            children = await asyncio.to_thread(self._client.get_all_children, page_id)
        except Exception:
            return

        for child in children:
            child_id = str(child.get("id", ""))
            if not child_id:
                continue
            # Light pacing — the sync client already sleeps between paginated
            # list calls, this sleeps between page fetches.
            await asyncio.to_thread(time.sleep, _TREE_WALK_DELAY)
            await self._walk(
                child_id,
                _depth=_depth + 1,
                summaries=summaries,
                seen_ids=seen_ids,
                max_pages=max_pages,
                on_progress=on_progress,
            )

    # ------------------------------------------------------------------ #
    # JSON → dataclass                                                    #
    # ------------------------------------------------------------------ #

    def _summary_from_json(self, item: dict) -> SourcePageSummary:
        space_key = item.get("space", {}).get("key", "")
        return SourcePageSummary(
            id=f"confluence_server/{space_key}/{item['id']}",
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
            id=f"confluence_server/{space_key}/{item['id']}",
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
        webui = item.get("_links", {}).get("webui", "")
        if webui:
            return urljoin(self._base_url + "/", webui.lstrip("/"))
        return f"{self._base_url}/pages/viewpage.action?pageId={item['id']}"

    @staticmethod
    def _strip_prefix(page_id: str) -> str:
        # Accept either the composite id ("confluence_server/<space>/<n>") or a
        # raw numeric id.
        if "/" in page_id:
            return page_id.rsplit("/", 1)[-1]
        return page_id


def _labels(item: dict) -> list[str]:
    return [
        label.get("name", "")
        for label in item.get("metadata", {}).get("labels", {}).get("results", [])
        if label.get("name")
    ]


def _parse_when(value: Any) -> datetime:
    if not value:
        from datetime import timezone as _tz
        return datetime.fromtimestamp(0, tz=_tz.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
