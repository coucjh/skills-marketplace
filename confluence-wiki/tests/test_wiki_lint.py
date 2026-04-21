from datetime import datetime, timedelta, timezone
from pathlib import Path

from wiki_compiler.models import (
    EntityExtraction,
    ExtractionCardMeta,
    KeyFact,
    Relationship,
)
from wiki_compiler.wiki.lint import lint
from wiki_compiler.wiki.page import write_extraction_card


def _meta(slug: str, source_id: str, **overrides) -> ExtractionCardMeta:
    defaults = dict(
        slug=slug,
        type="entity",
        category="benefit",
        confidence="high",
        source_id=source_id,
        source_url=f"https://example.atlassian.net/wiki/pages/{source_id.split('/')[-1]}",
        source_title="Source",
        source_version=1,
        last_verified=datetime(2026, 4, 20, tzinfo=timezone.utc),
        last_compiled=datetime.now(timezone.utc),
        related=[],
    )
    defaults.update(overrides)
    return ExtractionCardMeta(**defaults)


def _extraction(slug: str, related: list[str] | None = None, facts: list[str] | None = None) -> EntityExtraction:
    return EntityExtraction(
        entity_slug=slug,
        category="benefit",
        confidence="high",
        key_facts=[KeyFact(fact=f) for f in (facts or ["Some fact."])],
        relationships=[
            Relationship(related_entity=r, kind="related_to", description="x")
            for r in (related or [])
        ],
    )


def test_clean_wiki_has_no_issues(tmp_path: Path) -> None:
    # a has two cards (not single-source); b has two cards; they reference each other.
    write_extraction_card(tmp_path, _meta("a", "confluence/HB/1"), _extraction("a", related=["b"]))
    write_extraction_card(tmp_path, _meta("a", "confluence/HB/2"), _extraction("a", related=["b"]))
    write_extraction_card(tmp_path, _meta("b", "confluence/HB/3"), _extraction("b", related=["a"]))
    write_extraction_card(tmp_path, _meta("b", "confluence/HB/4"), _extraction("b", related=["a"]))
    findings = lint(tmp_path)
    assert findings.total_groups == 2
    assert findings.total_cards == 4
    assert findings.issue_count == 0


def test_broken_links_detected(tmp_path: Path) -> None:
    write_extraction_card(tmp_path, _meta("a", "confluence/HB/1"), _extraction("a", related=["b", "c"]))
    findings = lint(tmp_path)
    assert set(findings.broken_links.keys()) == {"b", "c"}
    assert findings.broken_links["b"] == ["a"]


def test_orphans_detected(tmp_path: Path) -> None:
    # a <-> b; c references nothing and is not referenced.
    write_extraction_card(tmp_path, _meta("a", "confluence/HB/1"), _extraction("a", related=["b"]))
    write_extraction_card(tmp_path, _meta("b", "confluence/HB/2"), _extraction("b", related=["a"]))
    write_extraction_card(tmp_path, _meta("c", "confluence/HB/3"), _extraction("c"))
    findings = lint(tmp_path)
    assert findings.orphans == ["c"]


def test_single_source_flagged(tmp_path: Path) -> None:
    write_extraction_card(tmp_path, _meta("a", "confluence/HB/1"), _extraction("a"))
    write_extraction_card(tmp_path, _meta("b", "confluence/HB/2"), _extraction("b"))
    write_extraction_card(tmp_path, _meta("b", "confluence/HB/3"), _extraction("b"))
    findings = lint(tmp_path)
    assert findings.single_source == ["a"]


def test_conflicts_detected(tmp_path: Path) -> None:
    # Inject a [CONFLICT] marker into a card body manually by editing after write.
    path = write_extraction_card(tmp_path, _meta("holiday", "confluence/HB/1"), _extraction("holiday"))
    content = path.read_text()
    path.write_text(content + "\n[CONFLICT] Source A says 8%, Source B says 9%.\n")

    findings = lint(tmp_path)
    assert len(findings.conflicts) == 1
    slug, snippet = findings.conflicts[0]
    assert slug == "holiday"
    assert "9%" in snippet


def test_stale_detected_above_threshold(tmp_path: Path) -> None:
    old = datetime.now(timezone.utc) - timedelta(days=30)
    fresh = datetime.now(timezone.utc) - timedelta(days=2)
    write_extraction_card(tmp_path, _meta("old", "confluence/HB/1", last_compiled=old), _extraction("old"))
    write_extraction_card(tmp_path, _meta("fresh", "confluence/HB/2", last_compiled=fresh), _extraction("fresh"))
    findings = lint(tmp_path, stale_after_days=7)
    stale_slugs = [s for s, _ in findings.stale]
    assert stale_slugs == ["old"]
    assert findings.stale[0][1] >= 30
