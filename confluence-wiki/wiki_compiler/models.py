from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class SourceType(str, Enum):
    CONFLUENCE = "confluence"


# --------------------------------------------------------------------------- #
# Source models — internal dataclasses                                        #
# --------------------------------------------------------------------------- #

@dataclass
class SourcePageSummary:
    id: str
    source_type: SourceType
    title: str
    url: str
    space: str
    last_modified: datetime
    version: int
    labels: list[str] = field(default_factory=list)


@dataclass
class SourcePage:
    id: str
    source_type: SourceType
    title: str
    url: str
    space: str
    body_markdown: str
    last_modified: datetime
    version: int
    labels: list[str] = field(default_factory=list)
    parent_id: str | None = None
    internal_link_ids: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Wiki index snapshot — passed to the router                                  #
# --------------------------------------------------------------------------- #

@dataclass
class WikiIndexEntry:
    slug: str
    title: str
    type: str
    category: str | None = None
    source_count: int = 0


@dataclass
class WikiIndexSummary:
    pages: list[WikiIndexEntry] = field(default_factory=list)

    @classmethod
    def empty(cls) -> "WikiIndexSummary":
        return cls()

    def render(self) -> str:
        if not self.pages:
            return "(empty — no wiki pages exist yet)"
        lines = [
            "| Slug | Title | Type | Category | Sources |",
            "| --- | --- | --- | --- | ---: |",
        ]
        for page in self.pages:
            lines.append(
                f"| {page.slug} | {page.title} | {page.type} "
                f"| {page.category or ''} | {page.source_count} |"
            )
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# LLM output schemas — Pydantic, parsed via client.messages.parse()           #
# --------------------------------------------------------------------------- #

class EntityCreate(BaseModel):
    slug: str = Field(description="Slugified, lowercase-hyphenated entity id")
    type: Literal["entity", "topic", "reference"]
    title: str = Field(description="Human-readable page title")


class RouterDecision(BaseModel):
    action: Literal["update", "create", "skip"]
    reasoning: str = Field(description="Short justification for the action")
    update_slugs: list[str] = Field(default_factory=list)
    create: list[EntityCreate] = Field(default_factory=list)
    skip_reason: str | None = None
    entities_mentioned: list[str] = Field(
        default_factory=list,
        description="All entity slugs discussed on the page (new or existing)",
    )


class KeyFact(BaseModel):
    fact: str = Field(description="A single atomic factual claim, stated standalone.")
    context: str | None = Field(
        default=None,
        description="Optional short context clarifying scope (e.g. 'for the NL office').",
    )


class Relationship(BaseModel):
    related_entity: str = Field(description="Slug of the related entity")
    kind: str = Field(description="Relationship verb/phrase: uses, owns, depends_on, etc.")
    description: str = Field(description="One-line description of the relationship")


class EntityExtraction(BaseModel):
    entity_slug: str
    category: str = Field(
        description="Kind of thing: service, team, concept, decision, process, runbook, policy, benefit, etc."
    )
    confidence: Literal["high", "medium", "low"]
    key_facts: list[KeyFact] = Field(default_factory=list)
    relationships: list[Relationship] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Wiki card model — one file per (entity_slug, source) pair                   #
# --------------------------------------------------------------------------- #

@dataclass
class ExtractionCardMeta:
    slug: str                                    # Entity slug
    type: Literal["entity", "topic", "reference"]
    category: str
    confidence: Literal["high", "medium", "low"]
    source_id: str                               # "confluence/HB/12345"
    source_url: str
    source_title: str
    source_version: int
    last_verified: datetime                      # From the Confluence page
    last_compiled: datetime | None = None        # When we wrote this card
    related: list[str] = field(default_factory=list)
