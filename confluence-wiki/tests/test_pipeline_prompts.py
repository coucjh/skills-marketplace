from datetime import datetime, timezone

from wiki_compiler.models import (
    EntityCreate,
    RouterDecision,
    SourcePage,
    SourceType,
    WikiIndexEntry,
    WikiIndexSummary,
)
from wiki_compiler.pipeline.extractor import _build_user_prompt as build_extract_prompt
from wiki_compiler.pipeline.router import _build_user_prompt as build_route_prompt


def _page(**overrides) -> SourcePage:
    defaults = dict(
        id="confluence/HB/12345",
        source_type=SourceType.CONFLUENCE,
        title="Holiday Allowance — NL",
        url="https://example.atlassian.net/wiki/spaces/HB/pages/12345",
        space="HB",
        body_markdown="Holiday allowance is 8% of gross salary, paid in May.",
        last_modified=datetime(2026, 4, 1, tzinfo=timezone.utc),
        version=3,
        labels=["benefit", "holiday"],
    )
    defaults.update(overrides)
    return SourcePage(**defaults)


def test_router_prompt_renders_page_and_empty_index():
    prompt = build_route_prompt(_page(), WikiIndexSummary.empty())
    assert "Holiday Allowance — NL" in prompt
    assert "Space: HB" in prompt
    assert "benefit, holiday" in prompt
    assert "(empty — no wiki pages exist yet)" in prompt
    assert "8% of gross salary" in prompt


def test_router_prompt_renders_index_rows():
    index = WikiIndexSummary(pages=[
        WikiIndexEntry(slug="payments-service", title="Payments Service", type="entity", category="service", source_count=3),
    ])
    prompt = build_route_prompt(_page(), index)
    assert "| payments-service | Payments Service | entity | service | 3 |" in prompt


def test_extractor_prompt_names_entity_and_inlines_page():
    prompt = build_extract_prompt(_page(), "holiday-allowance-nl")
    assert '"holiday-allowance-nl"' in prompt
    assert "8% of gross salary" in prompt
    assert prompt.rstrip().endswith('Extract structured facts and relationships about "holiday-allowance-nl".')


def test_router_decision_pydantic_rejects_invalid_action():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RouterDecision(action="delete", reasoning="n/a", entities_mentioned=[])


def test_router_decision_pydantic_accepts_minimal_create():
    decision = RouterDecision(
        action="create",
        reasoning="New entity.",
        create=[EntityCreate(slug="x", type="entity", title="X")],
        entities_mentioned=["x"],
    )
    assert decision.action == "create"
    assert decision.create[0].slug == "x"
