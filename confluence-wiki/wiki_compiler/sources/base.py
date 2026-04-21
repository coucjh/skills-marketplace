from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import SourcePage, SourcePageSummary


class Source(ABC):
    @abstractmethod
    async def list_pages(self, spaces: list[str]) -> list[SourcePageSummary]:
        ...

    @abstractmethod
    async def get_page(self, page_id: str) -> SourcePage:
        ...

    @abstractmethod
    async def get_pages_batch(self, page_ids: list[str]) -> list[SourcePage]:
        ...
