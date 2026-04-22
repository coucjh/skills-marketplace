"""Tests for ConfluenceServerSource using a fake sync client.

We don't exercise `requests` directly; we stub the `ConfluenceServerClient`
so tests run without any network and without bank credentials.
"""
from __future__ import annotations

import pytest

from wiki_compiler.sources.confluence_server import ConfluenceServerSource


def _page(
    *,
    page_id: str,
    title: str,
    space: str = "BANK",
    version: int = 1,
    body_storage: str = "<p>body</p>",
    ancestors: list[dict] | None = None,
    labels: list[str] | None = None,
) -> dict:
    return {
        "id": page_id,
        "title": title,
        "space": {"key": space},
        "version": {"number": version, "when": "2026-04-20T10:00:00.000Z"},
        "ancestors": ancestors or [],
        "body": {"storage": {"value": body_storage}},
        "metadata": {"labels": {"results": [{"name": n} for n in (labels or [])]}},
        "_links": {"webui": f"/display/{space}/{title.replace(' ', '+')}"},
    }


class FakeClient:
    """Stand-in for ConfluenceServerClient with canned responses."""

    def __init__(self, pages: dict[str, dict], children: dict[str, list[dict]]):
        self.pages = pages
        self.children = children
        self.base_url = "https://confluence.internal.example.com"
        self.get_page_calls: list[str] = []
        self.get_children_calls: list[str] = []

    def get_page(self, page_id: str) -> dict:
        self.get_page_calls.append(page_id)
        if page_id not in self.pages:
            raise KeyError(f"Unknown page {page_id}")
        return self.pages[page_id]

    def get_all_children(self, page_id: str) -> list[dict]:
        self.get_children_calls.append(page_id)
        return self.children.get(page_id, [])


@pytest.fixture
def three_page_tree() -> FakeClient:
    """Tree: root → [child-a, child-b]; child-a → [grandchild]."""
    pages = {
        "100": _page(page_id="100", title="Root", labels=["root"]),
        "200": _page(page_id="200", title="Child A", ancestors=[{"id": "100", "title": "Root"}]),
        "201": _page(page_id="201", title="Child B", ancestors=[{"id": "100", "title": "Root"}]),
        "300": _page(
            page_id="300",
            title="Grandchild",
            ancestors=[{"id": "100", "title": "Root"}, {"id": "200", "title": "Child A"}],
        ),
    }
    children = {
        "100": [{"id": "200"}, {"id": "201"}],
        "200": [{"id": "300"}],
        "201": [],
        "300": [],
    }
    return FakeClient(pages=pages, children=children)


def _make_source(client: FakeClient, **kwargs) -> ConfluenceServerSource:
    src = ConfluenceServerSource(
        url=client.base_url,
        bearer_token="fake-token",
        root_page_ids=kwargs.pop("root_page_ids", ["100"]),
        **kwargs,
    )
    src._client = client  # replace real client with fake
    return src


@pytest.mark.asyncio
async def test_list_pages_walks_tree_from_root(three_page_tree: FakeClient):
    source = _make_source(three_page_tree)
    summaries = await source.list_pages()

    assert len(summaries) == 4
    ids = [s.id.split("/")[-1] for s in summaries]
    # Root first, then depth-first descendants
    assert ids == ["100", "200", "300", "201"]
    # Composite ids use our SourceType prefix
    assert all(s.id.startswith("confluence_server/BANK/") for s in summaries)


@pytest.mark.asyncio
async def test_list_pages_respects_max_depth(three_page_tree: FakeClient):
    source = _make_source(three_page_tree, max_depth=1)
    summaries = await source.list_pages()

    ids = [s.id.split("/")[-1] for s in summaries]
    # max_depth=1 keeps root (depth 0) and direct children (depth 1), cuts grandchild
    assert "300" not in ids
    assert set(ids) == {"100", "200", "201"}


@pytest.mark.asyncio
async def test_list_pages_respects_max_pages_cap(three_page_tree: FakeClient):
    source = _make_source(three_page_tree)
    summaries = await source.list_pages(max_pages=2)

    assert len(summaries) == 2


@pytest.mark.asyncio
async def test_list_pages_deduplicates_across_roots():
    # Two roots that share a descendant must not double-count.
    pages = {
        "A": _page(page_id="A", title="Root A"),
        "B": _page(page_id="B", title="Root B"),
        "shared": _page(page_id="shared", title="Shared Child"),
    }
    children = {"A": [{"id": "shared"}], "B": [{"id": "shared"}], "shared": []}
    client = FakeClient(pages=pages, children=children)
    source = _make_source(client, root_page_ids=["A", "B"])

    summaries = await source.list_pages()
    ids = [s.id.split("/")[-1] for s in summaries]
    # shared appears exactly once
    assert ids.count("shared") == 1
    assert set(ids) == {"A", "B", "shared"}


@pytest.mark.asyncio
async def test_get_page_returns_source_page_with_markdown(three_page_tree: FakeClient):
    three_page_tree.pages["999"] = _page(
        page_id="999",
        title="Policy",
        body_storage="<h1>Policy</h1><p>Rules.</p>",
        labels=["policy"],
    )
    source = _make_source(three_page_tree)

    page = await source.get_page("999")
    assert page.id == "confluence_server/BANK/999"
    assert page.title == "Policy"
    assert page.version == 1
    assert "Policy" in page.body_markdown
    assert page.labels == ["policy"]


@pytest.mark.asyncio
async def test_get_page_accepts_composite_id(three_page_tree: FakeClient):
    source = _make_source(three_page_tree)
    page = await source.get_page("confluence_server/BANK/100")
    assert page.title == "Root"


@pytest.mark.asyncio
async def test_ignored_spaces_arg(three_page_tree: FakeClient):
    """The Server adapter explicitly ignores `spaces` — tree walk is the discovery model."""
    source = _make_source(three_page_tree)
    # Passing a bogus spaces list should still return the same 4 pages.
    summaries = await source.list_pages(spaces=["DOES_NOT_EXIST"])
    assert len(summaries) == 4
