# Enterprise LLM Wiki — Implementation Plan

## Executive summary

Build an enterprise-grade LLM Wiki: a persistent, cross-linked markdown knowledge base that is compiled and maintained by LLMs from live enterprise data sources. Agents across the organisation consume the wiki as their primary knowledge layer, falling back to live APIs only when the wiki is stale or incomplete.

This implements the Karpathy LLM Wiki pattern (April 2026) with three enterprise extensions that no existing implementation has: multi-source ingest from live systems (Confluence Cloud + Azure DevOps Wiki for v1), provenance tracking on every claim, and domain-scoped agent consumption via skills.

The wiki is a git repo of markdown files. Knowledge compounds over time — each new source enriches existing pages rather than creating duplicates. The synthesis tax is paid once at ingest, not on every query.

---

## 1. Architecture

### 1.1 The four layers

```
┌─────────────────────────────────────────────────────────────┐
│  Layer 1 — Raw sources (immutable, live)                    │
│  Confluence Cloud · Azure DevOps Wiki · (future: Slack, …)  │
└──────────────────────────┬──────────────────────────────────┘
                           │  Source adapters fetch + convert
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  Layer 2 — Ingest pipeline (LLM-driven compilation)         │
│  Router → Entity extractor → Synthesiser → Cross-linker     │
└──────────────────────────┬──────────────────────────────────┘
                           │  Writes compiled pages
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  Layer 3 — The wiki (git-versioned markdown)                │
│  Entity pages · Topic pages · index.md · log.md             │
│  Every claim carries: source_id, page_url, last_verified    │
└──────────────────────────┬──────────────────────────────────┘
                           │  Skills + agents read
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  Layer 4 — Schema + skills (agent consumption)              │
│  SCHEMA.md · /dev-setup · /architecture · /runbook          │
│  Agents read wiki first → fall back to live MCP → file      │
│  valuable answers back into wiki (compounding loop)         │
└─────────────────────────────────────────────────────────────┘
```

### 1.2 Design principles

**Provenance is mandatory.** Every synthesised claim in the wiki must cite its source page ID, URL, and the timestamp when the source was last read. Without this, the wiki is an untrusted cache. With it, any human or agent can verify a claim by following the link.

**Sources are immutable.** The wiki never writes back to Confluence or ADO Wiki. The wiki is a derived artifact, like a compiled binary. The sources are the source code.

**The wiki is git-versioned.** Every ingest operation is a git commit. You get full diff history, rollback, and the ability to review what the LLM changed. This is the audit trail the DokuWiki founder's critique called for.

**Incremental over full.** After the first compile, subsequent runs only process pages that changed since the last run. This keeps ingest cost manageable.

**Entity-centric, not page-centric.** The wiki is organised by entity (a service, a team, a concept, a decision), not by source page. A single wiki entity page may synthesise information from 5 Confluence pages, 2 ADO Wiki pages, and a Slack thread. This is the compounding mechanism.

---

## 2. Source adapters

### 2.1 Source interface

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

class SourceType(str, Enum):
    CONFLUENCE = "confluence"
    AZURE_DEVOPS_WIKI = "azure_devops_wiki"

@dataclass
class SourcePage:
    """A page from a source system, converted to markdown."""
    id: str                           # Unique ID within the source
    source_type: SourceType
    title: str
    url: str                          # Human-browsable URL
    space_or_project: str             # Confluence space key or ADO project
    body_markdown: str                # Page content converted to markdown
    last_modified: datetime
    labels: list[str] = field(default_factory=list)
    parent_id: str | None = None
    internal_link_ids: list[str] = field(default_factory=list)

@dataclass
class SourcePageSummary:
    """Lightweight metadata for discovery/ranking (no body)."""
    id: str
    source_type: SourceType
    title: str
    url: str
    space_or_project: str
    last_modified: datetime
    labels: list[str] = field(default_factory=list)
    content_hash: str | None = None   # For change detection

class Source(ABC):
    @abstractmethod
    async def list_pages(self, spaces: list[str]) -> list[SourcePageSummary]:
        """Discover all pages in the given spaces/projects.
        Returns metadata only — no page bodies."""

    @abstractmethod
    async def get_page(self, page_id: str) -> SourcePage:
        """Fetch full page content, converted to markdown."""

    @abstractmethod
    async def get_pages_batch(self, page_ids: list[str]) -> list[SourcePage]:
        """Fetch multiple pages efficiently."""
```

### 2.2 Confluence Cloud adapter

**Auth:** API token via `CONFLUENCE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN` environment variables.

**Library:** `atlassian-python-api` for REST interactions, `beautifulsoup4` + `markdownify` for XHTML-to-markdown conversion.

**Key implementation details:**

`list_pages()` uses CQL: `space in ("X","Y") AND type = page` with pagination (limit=100 per request). Extracts `content_hash` from the page's version number — if the version hasn't changed, the content hasn't changed.

`get_page()` fetches `body.storage` format (XHTML) and converts to markdown. The converter handles Confluence-specific elements:

| Confluence element | Markdown output |
|---|---|
| `<ac:structured-macro name="code">` | Fenced code block with language |
| `<ac:structured-macro name="info/note/warning">` | Blockquote with emoji prefix |
| `<ac:structured-macro name="toc">` | Stripped (useless in compiled wiki) |
| `<ac:structured-macro name="include">` | Link to included page |
| `<ac:structured-macro name="status">` | Inline badge `[STATUS: value]` |
| `<ac:link>` / `<ri:page>` | Markdown link with page ID preserved |
| `<ac:image>` | Image markdown with original URL |
| `<ac:emoticon>` | Stripped |
| Unknown macros | Blockquote with macro name + raw content |

`internal_link_ids` are extracted from `<ri:page ri:content-id="...">` attributes during conversion. These drive the cross-linker later.

### 2.3 Azure DevOps Wiki adapter

**Auth:** PAT via `ADO_ORGANIZATION`, `ADO_PROJECT`, `ADO_PAT` environment variables.

**Library:** `httpx` directly against REST v7.1.

**Key implementation details:**

`list_pages()` uses `POST /_apis/wiki/wikis/{id}/pagesbatch` which returns all pages in one call. Supports continuation tokens for large wikis.

`get_page()` uses `GET /pages?path={path}&includeContent=true`. The body is already markdown — the adapter only needs to normalise line endings and extract internal wiki links from `[text](/path)` patterns.

`content_hash` is derived from the page's `gitItemPath` and the wiki repo's latest commit hash for that path (available via the git data provider endpoint).

### 2.4 Adding a new source

To add SharePoint, Slack, Notion, or any other source:

1. Create a new file in `sources/` implementing the `Source` ABC.
2. Add the source's configuration section to `config.yaml`.
3. Register it in the source factory in `__main__.py`.

The ingest pipeline, wiki, and skills don't change. This is the whole point of the abstraction.

---

## 3. Ingest pipeline

The ingest pipeline is the LLM-driven compilation step. It reads source pages and produces wiki pages. This is the most complex component.

### 3.1 Pipeline stages

```
Source pages (markdown)
        │
        ▼
   ┌─────────┐
   │  Router  │  Decides: new entity, update existing, or skip
   └────┬─────┘
        │
        ▼
   ┌──────────────────┐
   │ Entity extractor  │  Identifies entities mentioned in the page
   └────┬──────────────┘
        │
        ▼
   ┌──────────────┐
   │  Synthesiser  │  Merges new info into existing wiki pages
   └────┬─────────┘
        │
        ▼
   ┌──────────────┐
   │  Cross-linker │  Updates [[wiki-links]], index.md, log.md
   └──────────────┘
```

### 3.2 Router

The router reads a source page and the current `index.md`, then decides what to do:

**Prompt (simplified):**

```
You are the router for an enterprise knowledge wiki. Given:
- A source page (title, body, metadata)
- The current wiki index (list of existing entity/topic pages)

Decide:
1. Which existing wiki pages should be UPDATED with information from
   this source? List their slugs.
2. Should any NEW wiki pages be CREATED? If so, suggest slug and type
   (entity | topic | reference).
3. Should this source be SKIPPED? (e.g., it's a template, a draft,
   or contains no useful information.)

Respond in JSON:
{
  "action": "update" | "create" | "skip",
  "update_slugs": ["payments-service", "kafka"],
  "create": [{"slug": "new-pricing-engine", "type": "entity"}],
  "skip_reason": null,
  "entities_mentioned": ["payments-service", "kafka", "pricing-engine"]
}
```

The router runs once per source page. Cost: 1 LLM call per page.

### 3.3 Entity extractor

Given the router's output, the entity extractor reads the source page and produces structured extractions for each entity mentioned:

**Prompt (simplified):**

```
Extract information about the entity "{{entity_slug}}" from this source page.

Return:
- key_facts: list of factual claims about this entity from this page
- relationships: how this entity relates to others mentioned
- category: what kind of thing this is (service, team, concept, decision, process)
- confidence: how confident you are this page is about this entity (high/medium/low)

For each key_fact, preserve enough context to be useful standalone.
Do not hallucinate — only extract what is explicitly stated.
```

### 3.4 Synthesiser

The synthesiser is the core of the compounding mechanism. It takes:

1. The existing wiki page for an entity (if one exists).
2. The new extractions from the entity extractor.
3. The source metadata (for provenance).

And produces an updated wiki page.

**Prompt (simplified):**

```
You are maintaining a wiki page for "{{entity_slug}}".

EXISTING PAGE:
{{existing_page_content or "This is a new page."}}

NEW INFORMATION from source "{{source_title}}" ({{source_url}}):
{{extracted_facts}}

Instructions:
1. MERGE the new information into the existing page. Do not duplicate
   what's already there. If the new info contradicts existing content,
   keep both and add a [CONFLICT] marker.
2. For every claim, add an inline provenance citation:
   <!-- source: {{source_type}}/{{source_id}} verified: {{timestamp}} -->
3. Preserve existing provenance citations for unchanged content.
4. Use [[wiki-links]] for any entity that has or should have its own page.
5. Maintain these frontmatter fields:
   ---
   slug: {{slug}}
   title: {{title}}
   type: entity | topic | reference
   sources: [list of source IDs that contributed]
   last_compiled: {{timestamp}}
   ---
6. If this is a new page, create it with a clean structure appropriate
   to the entity type.

Output the complete updated markdown page.
```

Cost: 1 LLM call per entity page updated. A single source page might update 2-5 entity pages, so expect 2-5 LLM calls per source page ingested.

### 3.5 Cross-linker

After all entity pages are updated, the cross-linker:

1. Scans all wiki pages for `[[slug]]` references.
2. Verifies each link target exists. If not, adds it to a "missing pages" list.
3. Updates `index.md` with new/changed pages.
4. Appends an entry to `log.md` recording what was ingested and what changed.

This stage is deterministic (no LLM needed) — it's pure text processing.

### 3.6 Cost model

Per source page ingested:

| Stage | LLM calls | Est. tokens (in+out) |
|---|---|---|
| Router | 1 | ~3,000 |
| Entity extractor | 1-3 (per entity mentioned) | ~2,000 each |
| Synthesiser | 1-3 (per entity page updated) | ~4,000 each |
| Cross-linker | 0 | 0 |
| **Total per source page** | **3-7** | **~15,000-25,000** |

For an initial compile of 200 source pages: ~600-1400 LLM calls, ~4-6M tokens. At Claude Sonnet pricing, roughly $15-25 for the first full compile. Incremental runs (10-20 changed pages) would be ~$1-3.

---

## 4. Wiki structure

### 4.1 Directory layout

```
wiki/
├── _schema/
│   ├── SCHEMA.md              # Wiki conventions, page types, frontmatter spec
│   └── AGENTS.md              # Instructions for agents consuming the wiki
├── entities/
│   ├── payments-service.md
│   ├── auth-service.md
│   ├── kafka.md
│   └── ...
├── topics/
│   ├── adr-014-kafka-migration.md
│   ├── local-dev-environment.md
│   └── ...
├── references/
│   ├── runbook-payments-high-latency.md
│   └── ...
├── index.md                   # Master index: all pages, summaries, links
├── log.md                     # Chronological ingest/query/lint log
└── compile_state.json         # Machine-readable state for incremental runs
```

### 4.2 Page frontmatter schema

Every wiki page has YAML frontmatter:

```yaml
---
slug: payments-service
title: Payments Service
type: entity                     # entity | topic | reference
category: service                # service | team | concept | decision | process | runbook
sources:
  - id: "confluence/DEV/12345"
    url: "https://company.atlassian.net/wiki/spaces/DEV/pages/12345"
    title: "Payments Service — Local Setup"
    last_verified: "2026-04-20T10:30:00Z"
  - id: "azure_devops_wiki/platform/payments-overview"
    url: "https://dev.azure.com/company/platform/_wiki/wikis/..."
    title: "Payments Overview"
    last_verified: "2026-04-19T14:00:00Z"
last_compiled: "2026-04-20T10:35:00Z"
related: [kafka, auth-service, pricing-engine]
---
```

### 4.3 Inline provenance

Within the page body, every synthesised claim carries an HTML comment citation:

```markdown
Payments Service runs on Kubernetes 1.28 in the `prod-eu-west` cluster.
<!-- source: confluence/DEV/12345 verified: 2026-04-20T10:30:00Z -->

The service processes approximately 50,000 transactions per day.
<!-- source: azure_devops_wiki/platform/payments-overview verified: 2026-04-19 -->
```

These comments are invisible to human readers in rendered markdown but parseable by the lint operation and by agents that need to assess claim freshness.

### 4.4 index.md

```markdown
# Wiki Index

Last compiled: 2026-04-20 10:35 UTC
Total pages: 87 (42 entities, 28 topics, 17 references)
Sources: Confluence Cloud (DEV, ENGINEERING, ARCH, OPS), Azure DevOps Wiki (platform)

## Entities

| Page | Category | Sources | Last compiled |
|------|----------|---------|---------------|
| [[payments-service]] | service | 3 | 2026-04-20 |
| [[auth-service]] | service | 2 | 2026-04-20 |
| [[kafka]] | concept | 4 | 2026-04-20 |
| ... | | | |

## Topics
...

## References
...

## Missing pages (referenced but not yet created)
- [[pricing-engine]] — mentioned in payments-service, auth-service
- [[vault-secrets]] — mentioned in local-dev-environment
```

### 4.5 log.md

```markdown
# Wiki Log

## [2026-04-20 10:35] ingest | Confluence/DEV batch

Processed 15 pages from DEV space.
- Updated: payments-service, auth-service, kafka (3 pages)
- Created: pricing-engine (1 new entity)
- Skipped: 11 pages (templates, drafts, unchanged)
- Conflicts detected: 0
- Total LLM calls: 28
- Duration: 4m 12s

## [2026-04-19 16:00] ingest | Azure DevOps/platform batch
...
```

---

## 5. SCHEMA.md — the wiki's operating manual

This file tells both humans and LLMs how the wiki works. It's the Karpathy "schema layer" adapted for enterprise.

```markdown
# Wiki Schema

This wiki is maintained by LLMs and consumed by both humans and AI agents.

## Page types

- **Entity**: A single thing — a service, a team, a person, a technology.
  One page per entity. Multiple sources contribute to the same page.
- **Topic**: A subject that spans entities — an ADR, a design pattern,
  a setup guide. Cross-references entities liberally.
- **Reference**: Operational content — runbooks, checklists, incident
  response procedures. Optimised for quick scanning under pressure.

## Conventions

- Filenames are slugified: `payments-service.md`, not `Payments Service.md`
- Internal links use [[slug]] format: [[payments-service]], [[kafka]]
- Every page has YAML frontmatter (see spec in SCHEMA.md)
- Every factual claim has an inline provenance comment
- Conflicts between sources are marked with [CONFLICT] and both versions kept

## Operations

### Ingest
Add new source material. The LLM reads the source, extracts entities,
updates existing pages, creates new pages, and updates the index.

### Query
Ask questions against the wiki. Read index.md first to find relevant
pages. If the wiki doesn't have the answer, fall back to live API search
via mcp-atlassian or ADO REST. If the answer is valuable, file it back
as a new wiki page or update to an existing one.

### Lint
Health-check the wiki. Look for:
- Stale pages (source modified after last_verified)
- Broken [[wiki-links]] (target doesn't exist)
- Orphan pages (no inbound links)
- [CONFLICT] markers that haven't been resolved
- Pages with only one source (low confidence)
- Missing pages (referenced but never created)

### Compile-back
When an agent produces a valuable answer to a query (a synthesis,
a comparison, a troubleshooting resolution), file it back into the
wiki as a new page or an update. This is the compounding loop.
```

---

## 6. CLI interface

```bash
# Full compile from all sources
python -m wiki_compiler compile

# Compile from a single source
python -m wiki_compiler compile --source confluence

# Incremental (only changed pages since last compile)
python -m wiki_compiler compile --incremental

# Compile specific spaces/projects only
python -m wiki_compiler compile --spaces DEV,ENGINEERING

# Dry run (show what would change, don't write)
python -m wiki_compiler compile --dry-run

# Lint the wiki
python -m wiki_compiler lint

# Show stats (page counts, source coverage, staleness)
python -m wiki_compiler stats

# Show ingest cost estimate for a full/incremental compile
python -m wiki_compiler estimate

# Ingest a single page by ID (useful for testing)
python -m wiki_compiler ingest-page --source confluence --id 12345
```

---

## 7. Project structure

```
enterprise-llm-wiki/
├── wiki_compiler/
│   ├── __init__.py
│   ├── __main__.py                 # CLI entrypoint (click)
│   ├── config.py                   # Config loading, env var resolution
│   ├── models.py                   # SourcePage, SourcePageSummary, WikiPage
│   │
│   ├── sources/
│   │   ├── __init__.py
│   │   ├── base.py                 # Source ABC
│   │   ├── confluence.py           # Confluence Cloud adapter
│   │   ├── azure_devops.py         # Azure DevOps Wiki adapter
│   │   └── converters/
│   │       ├── __init__.py
│   │       ├── confluence_xhtml.py # Confluence storage format → markdown
│   │       └── markdown_clean.py   # ADO markdown normalisation
│   │
│   ├── pipeline/
│   │   ├── __init__.py
│   │   ├── router.py               # Decides update/create/skip
│   │   ├── extractor.py            # Entity extraction from source pages
│   │   ├── synthesiser.py          # Merges new info into wiki pages
│   │   ├── crosslinker.py          # [[wiki-links]], index.md, log.md
│   │   └── prompts/
│   │       ├── router.md           # Router system prompt
│   │       ├── extractor.md        # Extractor system prompt
│   │       └── synthesiser.md      # Synthesiser system prompt
│   │
│   ├── wiki/
│   │   ├── __init__.py
│   │   ├── state.py                # compile_state.json read/write
│   │   ├── index.py                # index.md generation
│   │   ├── lint.py                 # Wiki health checks
│   │   └── git.py                  # Git commit after each ingest
│   │
│   └── llm/
│       ├── __init__.py
│       └── client.py               # Anthropic API wrapper with retry/rate limiting
│
├── wiki/                            # The compiled wiki (git-versioned output)
│   ├── _schema/
│   │   ├── SCHEMA.md
│   │   └── AGENTS.md
│   ├── entities/
│   ├── topics/
│   ├── references/
│   ├── index.md
│   ├── log.md
│   └── compile_state.json
│
├── skills/                          # Agent skills that consume the wiki
│   ├── dev-setup/
│   │   └── SKILL.md
│   ├── architecture/
│   │   └── SKILL.md
│   └── runbook/
│       └── SKILL.md
│
├── config.yaml
├── .env.example
├── pyproject.toml
├── README.md
└── tests/
    ├── test_confluence_converter.py
    ├── test_router.py
    ├── test_synthesiser.py
    └── fixtures/
        ├── confluence_page.html     # Real Confluence XHTML for testing
        └── ado_wiki_page.md         # Real ADO wiki page for testing
```

---

## 8. Configuration

```yaml
# config.yaml

wiki:
  output_dir: ./wiki
  auto_commit: true           # Git commit after each ingest
  commit_message_prefix: "wiki: "

llm:
  model: claude-sonnet-4-20250514
  max_concurrent_calls: 5     # Rate limiting for API calls
  max_tokens_per_call: 4096

pipeline:
  max_entities_per_source_page: 5   # Cap extraction breadth
  max_wiki_pages_per_ingest: 10     # Cap how many pages one source can update
  skip_labels:                      # Source pages with these labels are skipped
    - draft
    - template
    - archived
  conflict_strategy: keep_both      # keep_both | prefer_newer | prefer_source

sources:
  confluence:
    url: ${CONFLUENCE_URL}
    email: ${CONFLUENCE_EMAIL}
    api_token: ${CONFLUENCE_API_TOKEN}
    spaces:
      - DEV
      - ENGINEERING
      - ARCH
      - OPS
      - SRE

  azure_devops:
    organization: ${ADO_ORGANIZATION}
    project: ${ADO_PROJECT}
    pat: ${ADO_PAT}
    wikis:
      - platform-wiki
```

```env
# .env.example
CONFLUENCE_URL=https://yourcompany.atlassian.net
CONFLUENCE_EMAIL=you@yourcompany.com
CONFLUENCE_API_TOKEN=your-token-here

ADO_ORGANIZATION=yourorg
ADO_PROJECT=yourproject
ADO_PAT=your-pat-here

ANTHROPIC_API_KEY=your-api-key-here
```

---

## 9. Dependencies

```toml
# pyproject.toml [project.dependencies]
atlassian-python-api     # Confluence REST client
httpx                    # Async HTTP for ADO + Confluence analytics
beautifulsoup4           # Confluence XHTML parsing
markdownify              # HTML → markdown base conversion
anthropic                # Claude API client
pyyaml                   # Config file
click                    # CLI framework
python-slugify           # Filename generation
gitpython                # Auto-commit after ingest
rich                     # CLI progress bars and tables
```

---

## 10. Build order

### Phase 1: Foundation (2 days)

**Goal:** Source adapters work, you can list and fetch pages from both Confluence and ADO Wiki.

Build:
- `models.py` (all dataclasses)
- `config.py` (YAML loading, env var resolution)
- `sources/base.py` (Source ABC)
- `sources/confluence.py` (list_pages + get_page with XHTML converter)
- `sources/azure_devops.py` (list_pages + get_page)
- `__main__.py` with a `stats` command

**Test:** `python -m wiki_compiler stats` prints page counts per source/space.

**Hardest part:** The Confluence XHTML converter. Start with paragraphs, headings, code blocks, links, and tables. Add macro handlers incrementally.

### Phase 2: Router + extractor (1.5 days)

**Goal:** Given a source page, the system can decide what to do with it and extract entities.

Build:
- `llm/client.py` (Anthropic API wrapper with retry)
- `pipeline/prompts/router.md` and `pipeline/prompts/extractor.md`
- `pipeline/router.py`
- `pipeline/extractor.py`

**Test:** `python -m wiki_compiler ingest-page --source confluence --id 12345 --dry-run` prints the router decision and extracted entities.

**Hardest part:** Prompt engineering for the router. It needs to match entities across sources ("Payments Service" in Confluence = "payments-svc" in ADO). Expect 2-3 prompt iterations.

### Phase 3: Synthesiser + wiki output (2 days)

**Goal:** End-to-end ingest produces actual wiki pages with provenance.

Build:
- `pipeline/prompts/synthesiser.md`
- `pipeline/synthesiser.py`
- `pipeline/crosslinker.py`
- `wiki/state.py` (compile_state.json)
- `wiki/index.py` (index.md generation)
- `wiki/git.py` (auto-commit)

**Test:** `python -m wiki_compiler compile --spaces DEV --incremental` produces wiki pages, index, log, and a git commit.

**Hardest part:** The synthesiser prompt. It must merge new information without duplicating or contradicting existing content. This is the core of the pattern and will need the most tuning.

### Phase 4: Lint + incremental (1 day)

**Goal:** The wiki can self-diagnose and subsequent compiles only process changes.

Build:
- `wiki/lint.py` (all health checks)
- Incremental logic in `compile` command (compare compile_state.json against source hashes)
- `estimate` command (cost projection)

**Test:** `python -m wiki_compiler lint` reports staleness, broken links, orphans, conflicts.

### Phase 5: Skill integration (0.5 days)

**Goal:** The three skills we already wrote now read from the wiki first.

Update:
- Each `SKILL.md` gets a new "Wiki search" section at the top of the search strategy.
- Add instructions: "Before using confluence_search, check wiki/index.md for matching pages. Read the wiki page. Only fall back to live API if the wiki page is stale (last_compiled > 7 days) or doesn't exist."
- Add "compile-back" instructions: "If your answer synthesises information that isn't already in the wiki, suggest adding it."

**Test:** Invoke `/dev-setup payments-service` and verify the agent reads from the wiki before hitting the API.

### Phase 6: Hardening (1 day)

Build:
- Rate limiting and retry logic for LLM calls
- Proper error handling (source API failures, LLM refusals, malformed responses)
- Progress bars (rich) for long compiles
- Tests with real fixture data

**Total estimated effort: 8-9 days of focused development.**

---

## 11. Open decisions

### 11.1 Image handling
**Options:** (a) Leave as external URLs — simplest, images break offline. (b) Download to `wiki/assets/` — complete but bloats repo.
**Recommendation:** External URLs for v1. Images rarely change the substance; they're supplementary.

### 11.2 Wiki page size limits
**Risk:** A heavily-referenced entity (e.g., "Kubernetes") could accumulate so much information that its wiki page exceeds a useful context window size.
**Recommendation:** Cap entity pages at ~3000 words. If a page grows beyond that, the synthesiser should split it into sub-pages (e.g., `kubernetes.md` → `kubernetes.md` + `kubernetes-networking.md`).

### 11.3 Human review workflow
**Question:** Should wiki updates be auto-committed, or should they go through a PR/review process?
**Recommendation:** Auto-commit for v1 (speed matters for adoption). Add a weekly human review of the git diff as a lightweight governance process. Move to PRs later if trust issues emerge.

### 11.4 LLM model choice
**Question:** Use Claude Sonnet (cheaper, faster) or Claude Opus (smarter, slower) for the pipeline stages?
**Recommendation:** Sonnet for the router and extractor (high-volume, simpler tasks). Sonnet for the synthesiser too — it's good enough for merge operations and the cost difference matters at scale. Reserve Opus for the lint operation where subtlety matters (detecting contradictions, assessing staleness).

### 11.5 Compile-back governance
**Question:** When an agent files a good answer back into the wiki, should it go through the full ingest pipeline (router → extractor → synthesiser) or be written directly?
**Recommendation:** Full pipeline. The answer is a "source" like any other. The pipeline ensures it gets proper provenance, cross-linking, and deduplication.

---

## 12. Success criteria

The wiki is working when:

1. **Coverage:** Top 50 most-referenced entities in Confluence and ADO Wiki each have a wiki page.
2. **Freshness:** No wiki page is more than 7 days behind its source.
3. **Accuracy:** A spot-check of 20 random claims in the wiki traces back to a valid source via provenance.
4. **Speed:** An agent answering a question from the wiki (no API calls) responds in under 3 seconds. An agent falling back to live API takes 10-15 seconds.
5. **Compounding:** After 4 weeks, the wiki has pages that synthesise information from 3+ sources — information no single source contains.
