from datetime import datetime, timezone
from pathlib import Path

from wiki_compiler.models import (
    EntityExtraction,
    ExtractionCardMeta,
    KeyFact,
    Relationship,
)
from wiki_compiler.wiki.index import render_index
from wiki_compiler.wiki.log import LogEntry, append_log_entry
from wiki_compiler.wiki.page import (
    iter_entity_slugs,
    list_cards_for_slug,
    read_extraction_card,
    write_extraction_card,
)
from wiki_compiler.wiki.state import CompileState


def _meta(slug: str, source_id: str, **overrides) -> ExtractionCardMeta:
    defaults = dict(
        slug=slug,
        type="entity",
        category="benefit",
        confidence="high",
        source_id=source_id,
        source_url=f"https://example.atlassian.net/wiki/pages/{source_id.split('/')[-1]}",
        source_title="Source Page",
        source_version=1,
        last_verified=datetime(2026, 4, 20, tzinfo=timezone.utc),
        last_compiled=datetime(2026, 4, 21, tzinfo=timezone.utc),
        related=[],
    )
    defaults.update(overrides)
    return ExtractionCardMeta(**defaults)


def _extraction(slug: str) -> EntityExtraction:
    return EntityExtraction(
        entity_slug=slug,
        category="benefit",
        confidence="high",
        key_facts=[
            KeyFact(fact="Holiday allowance is 8% of gross salary."),
            KeyFact(fact="Paid each year in May.", context="Netherlands office"),
        ],
        relationships=[
            Relationship(related_entity="pension-nl", kind="related_to", description="Both are statutory benefits"),
        ],
    )


def test_card_roundtrip(tmp_path: Path) -> None:
    meta = _meta("holiday-allowance-nl", "confluence/HB/594870325", related=["pension-nl"])
    path = write_extraction_card(tmp_path, meta, _extraction("holiday-allowance-nl"))
    assert path.exists()
    assert path.parent.name == "holiday-allowance-nl"
    assert path.parent.parent.name == "entities"
    assert path.name == "confluence-HB-594870325.md"

    rt = read_extraction_card(path)
    assert rt.meta.slug == "holiday-allowance-nl"
    assert rt.meta.source_id == "confluence/HB/594870325"
    assert rt.meta.confidence == "high"
    assert rt.meta.related == ["pension-nl"]
    assert "8% of gross salary" in rt.body_markdown
    assert "[[pension-nl]]" in rt.body_markdown


def test_multiple_cards_per_slug(tmp_path: Path) -> None:
    write_extraction_card(tmp_path, _meta("payments-service", "confluence/DEV/111"), _extraction("payments-service"))
    write_extraction_card(tmp_path, _meta("payments-service", "confluence/DEV/222"), _extraction("payments-service"))
    cards = list_cards_for_slug(tmp_path, "entity", "payments-service")
    assert len(cards) == 2
    sources = {c.meta.source_id for c in cards}
    assert sources == {"confluence/DEV/111", "confluence/DEV/222"}


def test_iter_entity_slugs_separates_types(tmp_path: Path) -> None:
    write_extraction_card(tmp_path, _meta("a", "confluence/X/1", type="entity"), _extraction("a"))
    write_extraction_card(tmp_path, _meta("b", "confluence/X/2", type="topic"), _extraction("b"))
    write_extraction_card(tmp_path, _meta("c", "confluence/X/3", type="reference"), _extraction("c"))
    slugs = iter_entity_slugs(tmp_path)
    assert ("entity", "a") in slugs
    assert ("topic", "b") in slugs
    assert ("reference", "c") in slugs


def test_index_groups_by_entity(tmp_path: Path) -> None:
    write_extraction_card(tmp_path, _meta("holiday-allowance-nl", "confluence/HB/1"), _extraction("holiday-allowance-nl"))
    write_extraction_card(tmp_path, _meta("holiday-allowance-nl", "confluence/HB/2"), _extraction("holiday-allowance-nl"))
    write_extraction_card(tmp_path, _meta("pension-nl", "confluence/HB/3"), _extraction("pension-nl"))

    index = render_index(tmp_path)
    assert "[[holiday-allowance-nl]]" in index
    assert "[[pension-nl]]" in index
    # holiday-allowance-nl has 2 cards
    assert "| [[holiday-allowance-nl]] | benefit | 2 |" in index
    assert "2 entities" in index
    assert "3 source card(s)" in index


def test_index_reports_missing_links(tmp_path: Path) -> None:
    # holiday-allowance-nl's extraction links to pension-nl, which doesn't exist.
    write_extraction_card(tmp_path, _meta("holiday-allowance-nl", "confluence/HB/1"), _extraction("holiday-allowance-nl"))
    index = render_index(tmp_path)
    assert "## Missing pages" in index
    assert "`pension-nl`" in index


def test_state_persistence_unchanged(tmp_path: Path) -> None:
    state = CompileState()
    state.record("confluence/HB/12345", version=3, wiki_pages=["page-a"])
    path = tmp_path / "compile_state.json"
    state.save(path)

    loaded = CompileState.load(path)
    assert loaded.sources["confluence/HB/12345"].version == 3
    assert loaded.needs_processing("confluence/HB/12345", current_version=3) is False
    assert loaded.needs_processing("confluence/HB/12345", current_version=4) is True


def test_log_append_unchanged(tmp_path: Path) -> None:
    entry = LogEntry(
        source_description="Confluence/HB batch",
        processed=1,
        created_slugs=["holiday-allowance-nl"],
        llm_calls=3,
        input_tokens=10_000,
        output_tokens=1_200,
        cost_usd=0.042,
        duration_seconds=25.0,
    )
    path = append_log_entry(tmp_path, entry)
    assert path.read_text().startswith("# Wiki Log\n")
