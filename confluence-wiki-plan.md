# Confluence LLM Wiki — Implementation Plan (v1)

## Executive summary

Build an LLM-maintained wiki that compiles Confluence pages into a persistent, cross-linked, git-versioned markdown knowledge base. Agents consume the wiki as their primary knowledge layer and fall back to live Confluence search only when the wiki is stale or missing.

**v1 scope:** Confluence Cloud only. Single adapter, single source.
**Design principle carried forward:** the `Source` ABC stays in place so adding Azure DevOps Wiki, Slack, Notion, or SharePoint later is a matter of writing one adapter — not re-architecting.

The synthesis tax is paid once at ingest, not on every query. Each new Confluence page enriches existing wiki entities rather than creating duplicates.

---

## 1. Architecture

```
┌──────────────────────────────┐
│  Confluence Cloud            │   ← immutable source of truth
└─────────────┬────────────────┘
              │  Source adapter: fetch + convert XHTML → markdown
              ▼
┌──────────────────────────────┐
│  Ingest pipeline              │
│  Router → Extractor →         │   ← LLM-driven compilation
│  Synthesiser → Cross-linker   │
└─────────────┬────────────────┘
              │  Writes compiled pages
              ▼
┌──────────────────────────────┐
│  Wiki (git-versioned)         │
│  entities/ · topics/ ·        │
│  references/ · index.md ·     │
│  log.md                        │
│  Every claim carries provenance│
└─────────────┬────────────────┘
              │  Skills + agents read
              ▼
┌──────────────────────────────┐
│  confluence-qa skill +         │
│  domain skills                 │
│  Read wiki first; fall back to │
│  live Confluence via mcp       │
└──────────────────────────────┘
```

### Design principles

- **Provenance is mandatory.** Every claim cites its Confluence page ID, URL, and `last_verified` timestamp.
- **Sources are immutable.** The wiki never writes back to Confluence.
- **Git is the audit trail.** Every ingest is a commit. Full diff history, rollback, human review.
- **Incremental over full.** After first compile, subsequent runs only touch changed pages (detected via Confluence version number).
- **Entity-centric, not page-centric.** One entity → one wiki page, synthesising from N Confluence pages.

---

## 2. Confluence source adapter

### Interface

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime

@dataclass
class SourcePage:
    id: str                              # "confluence/<space>/<page_id>"
    title: str
    url: str
    space: str
    body_markdown: str
    last_modified: datetime
    labels: list[str] = field(default_factory=list)
    parent_id: str | None = None
    internal_link_ids: list[str] = field(default_factory=list)
    version: int = 0                     # Confluence page version

@dataclass
class SourcePageSummary:
    id: str
    title: str
    url: str
    space: str
    last_modified: datetime
    version: int
    labels: list[str] = field(default_factory=list)

class Source(ABC):
    @abstractmethod
    async def list_pages(self, spaces: list[str]) -> list[SourcePageSummary]: ...

    @abstractmethod
    async def get_page(self, page_id: str) -> SourcePage: ...

    @abstractmethod
    async def get_pages_batch(self, page_ids: list[str]) -> list[SourcePage]: ...
```

### Confluence implementation

**Auth:** `CONFLUENCE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN` env vars.

**Library:** `atlassian-python-api` for REST + pagination; `beautifulsoup4` + `markdownify` for XHTML→markdown; `httpx` for async throughput.

**`list_pages()`** — CQL `space in ("X","Y") AND type = page`, paginated at 100. Returns summaries only (no body). Change detection uses the `version` field — if version unchanged since last compile, skip.

**`get_page()`** — fetches `body.storage` (XHTML), runs through the converter below.

### XHTML → markdown converter

| Confluence element | Markdown output |
|---|---|
| `<ac:structured-macro name="code">` | Fenced code block with language |
| `<ac:structured-macro name="info/note/warning">` | Blockquote prefixed with `ℹ️` / `📝` / `⚠️` |
| `<ac:structured-macro name="toc">` | Stripped |
| `<ac:structured-macro name="include">` | Link to included page |
| `<ac:structured-macro name="status">` | `[STATUS: value]` inline |
| `<ac:link>` / `<ri:page>` | Markdown link, `content-id` preserved as anchor |
| `<ac:image>` | Image markdown with original CDN URL |
| `<ac:emoticon>` | Stripped |
| Unknown macros | Blockquote tagged `[macro: name]` with raw content |

`internal_link_ids` are extracted from `<ri:page ri:content-id="...">` — these feed the cross-linker.

### Adding another source later

Drop a new class in `sources/` implementing `Source`, register in the source factory, add a config block. The rest of the pipeline is unchanged.

---

## 3. Ingest pipeline

```
Source page (markdown)
      │
      ▼  Router        (1 LLM call): update / create / skip + entities mentioned
      │
      ▼  Extractor     (1-3 LLM calls): structured extraction per entity
      │
      ▼  Synthesiser   (1-3 LLM calls): merge into existing wiki pages
      │
      ▼  Cross-linker  (no LLM): [[links]], index.md, log.md
```

### Router

Given a source page + current `index.md`, decides:

```json
{
  "action": "update" | "create" | "skip",
  "update_slugs": ["payments-service", "kafka"],
  "create": [{"slug": "pricing-engine", "type": "entity"}],
  "skip_reason": null,
  "entities_mentioned": ["payments-service", "kafka", "pricing-engine"]
}
```

Skip triggers: labels in `skip_labels`, obviously templated/draft content, pages with no extractable facts.

### Extractor

Per entity, emits `key_facts`, `relationships`, `category`, `confidence`. Rule: no hallucination — only what's explicitly stated. Each fact retains enough context to stand alone.

### Synthesiser

The heart of the compounding mechanism. Takes:

1. Existing wiki page (or empty for new)
2. New extractions
3. Source metadata

Produces an updated wiki page that:
- Merges new info — no duplicates
- Marks contradictions with `[CONFLICT]` keeping both versions
- Inlines provenance on every claim: `<!-- source: confluence/<space>/<id> verified: <iso-timestamp> -->`
- Uses `[[slug]]` links for cross-referenced entities
- Maintains frontmatter (see §4.2)

### Cross-linker

Deterministic, no LLM:

1. Scan all pages for `[[slug]]` references
2. Flag missing targets in `index.md` "Missing pages" section
3. Regenerate `index.md`
4. Append entry to `log.md`

### Cost model (per source page)

| Stage | LLM calls | Tokens (in+out) |
|---|---|---|
| Router | 1 | ~3k |
| Extractor | 1–3 | ~2k each |
| Synthesiser | 1–3 | ~4k each |
| Cross-linker | 0 | 0 |
| **Total** | **3–7** | **~15–25k** |

Initial compile of 200 pages: ~600–1,400 LLM calls, 4–6M tokens. ~$15–25 on Sonnet. Incremental (10–20 changed pages): ~$1–3.

---

## 4. Wiki structure

### Directory

```
wiki/
├── _schema/
│   ├── SCHEMA.md                  # Conventions, page types, frontmatter
│   └── AGENTS.md                  # How agents should consume the wiki
├── entities/
│   ├── payments-service.md
│   └── …
├── topics/
│   ├── adr-014-kafka-migration.md
│   └── …
├── references/
│   ├── runbook-payments-high-latency.md
│   └── …
├── index.md                       # Master index
├── log.md                         # Ingest/query log
└── compile_state.json             # Incremental-compile state
```

### Frontmatter

```yaml
---
slug: payments-service
title: Payments Service
type: entity                       # entity | topic | reference
category: service                  # service | team | concept | decision | process | runbook
sources:
  - id: "confluence/DEV/12345"
    url: "https://company.atlassian.net/wiki/spaces/DEV/pages/12345"
    title: "Payments Service — Local Setup"
    version: 47
    last_verified: "2026-04-20T10:30:00Z"
last_compiled: "2026-04-20T10:35:00Z"
related: [kafka, auth-service]
---
```

### Inline provenance

```markdown
Payments Service runs on Kubernetes 1.28 in `prod-eu-west`.
<!-- source: confluence/DEV/12345 verified: 2026-04-20T10:30:00Z -->
```

HTML comments — invisible in rendered markdown, parseable by lint and staleness checks.

### index.md (sketch)

```markdown
# Wiki Index

Last compiled: 2026-04-20 10:35 UTC
Pages: 87 (42 entities · 28 topics · 17 references)
Source: Confluence Cloud (DEV, ENGINEERING, ARCH, OPS)

## Entities
| Page | Category | Sources | Last compiled |
|---|---|---|---|
| [[payments-service]] | service | 3 | 2026-04-20 |
| …  |

## Missing pages
- [[pricing-engine]] — referenced from payments-service, auth-service
```

### log.md (sketch)

```markdown
## [2026-04-20 10:35] ingest | Confluence/DEV batch
- Processed: 15 pages
- Updated: payments-service, auth-service, kafka
- Created: pricing-engine
- Skipped: 11 (templates, drafts, unchanged)
- LLM calls: 28 · Duration: 4m 12s
```

---

## 5. SCHEMA.md — operating manual for humans and agents

```markdown
# Wiki Schema

This wiki is compiled by LLMs from Confluence and consumed by both humans and agents.

## Page types
- **Entity** — one thing (service, team, person, tech). Multiple sources per page.
- **Topic** — subject spanning entities (ADRs, design patterns, setup guides).
- **Reference** — operational content (runbooks, checklists). Scan-optimised.

## Conventions
- Slugified filenames: `payments-service.md`
- Internal links: `[[slug]]`
- YAML frontmatter on every page
- Every claim carries a provenance comment
- Conflicts marked `[CONFLICT]`, both versions retained

## Operations
- **Ingest** — read Confluence, update/create pages.
- **Query** — read index.md first, then the relevant page. Fall back to live Confluence (mcp-atlassian) only if the wiki is stale or silent. Valuable answers should be filed back.
- **Lint** — staleness, broken [[links]], orphans, unresolved [CONFLICT]s, single-source pages, missing pages.
- **Compile-back** — agent-produced answers re-enter the pipeline as a new source.
```

---

## 6. CLI

```bash
python -m wiki_compiler compile                        # full compile
python -m wiki_compiler compile --incremental          # only changed pages
python -m wiki_compiler compile --spaces DEV,OPS       # scope to spaces
python -m wiki_compiler compile --dry-run              # show diff, don't write
python -m wiki_compiler ingest-page --id 12345         # single page (testing)
python -m wiki_compiler lint                           # health checks
python -m wiki_compiler stats                          # coverage, staleness
python -m wiki_compiler estimate                       # cost projection
```

---

## 7. Project structure

```
confluence-wiki/
├── wiki_compiler/
│   ├── __main__.py                 # CLI (click)
│   ├── config.py
│   ├── models.py                   # dataclasses
│   ├── sources/
│   │   ├── base.py                 # Source ABC (stays, even with 1 impl)
│   │   ├── confluence.py
│   │   └── converters/
│   │       └── confluence_xhtml.py
│   ├── pipeline/
│   │   ├── router.py
│   │   ├── extractor.py
│   │   ├── synthesiser.py
│   │   ├── crosslinker.py
│   │   └── prompts/
│   │       ├── router.md
│   │       ├── extractor.md
│   │       └── synthesiser.md
│   ├── wiki/
│   │   ├── state.py                # compile_state.json
│   │   ├── index.py                # index.md generator
│   │   ├── lint.py
│   │   └── git.py                  # auto-commit
│   └── llm/
│       └── client.py               # Anthropic wrapper, retry + rate limit
│
├── wiki/                            # the compiled wiki (output, git-versioned)
│   ├── _schema/
│   ├── entities/ · topics/ · references/
│   ├── index.md · log.md · compile_state.json
│
├── config.yaml
├── .env.example
├── pyproject.toml
└── tests/
    ├── test_confluence_converter.py
    ├── test_router.py
    ├── test_synthesiser.py
    └── fixtures/
        └── confluence_page.html    # real XHTML snapshot
```

---

## 8. Configuration

```yaml
# config.yaml
wiki:
  output_dir: ./wiki
  auto_commit: true
  commit_message_prefix: "wiki: "

llm:
  model: claude-sonnet-4-6
  max_concurrent_calls: 5
  max_tokens_per_call: 4096

pipeline:
  max_entities_per_source_page: 5
  max_wiki_pages_per_ingest: 10
  skip_labels: [draft, template, archived]
  conflict_strategy: keep_both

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
```

```env
# .env.example
CONFLUENCE_URL=https://yourcompany.atlassian.net
CONFLUENCE_EMAIL=you@yourcompany.com
CONFLUENCE_API_TOKEN=...
ANTHROPIC_API_KEY=...
```

---

## 9. Dependencies

```toml
atlassian-python-api
httpx
beautifulsoup4
markdownify
anthropic
pyyaml
click
python-slugify
gitpython
rich
```

---

## 10. Build order

### Phase 1 — Foundation (1.5 days)
- `models.py`, `config.py`, `sources/base.py`
- `sources/confluence.py` (list + get + XHTML converter)
- `__main__.py` with `stats` command

**Done when:** `python -m wiki_compiler stats` prints page counts per space.
**Hardest part:** the XHTML converter. Start with headings, paragraphs, code blocks, links, tables. Add macro handlers incrementally — drive it from real fixture pages.

### Phase 2 — Router + extractor (1.5 days)
- `llm/client.py` (retry, rate-limit, structured output)
- Router + extractor prompts and modules

**Done when:** `ingest-page --id <n> --dry-run` prints the routing decision + extracted entities.
**Hardest part:** prompt engineering for entity matching across pages ("Payments Service" == "payments-svc" == "Payments"). Expect 2–3 iterations.

### Phase 3 — Synthesiser + wiki output (2 days)
- Synthesiser prompt + module
- Cross-linker
- `wiki/state.py`, `wiki/index.py`, `wiki/git.py`

**Done when:** `compile --spaces DEV --incremental` produces wiki pages, index, log, and a git commit.
**Hardest part:** synthesiser prompt — merging without duplication or contradiction. Most tuning lives here.

### Phase 4 — Lint + incremental (1 day)
- `wiki/lint.py`: staleness, broken links, orphans, conflicts, missing pages
- Incremental logic (compare `compile_state.json` vs source version numbers)
- `estimate` command

### Phase 5 — Skill integration (0.5 days)
Update `confluence-qa/SKILL.md` so agents:
1. Read `wiki/index.md` first
2. Read the matching wiki page
3. Fall back to live Confluence **only** if the wiki page is stale (>7 days) or absent
4. Flag valuable novel answers for compile-back

### Phase 6 — Hardening (1 day)
- Rate limit + retry on LLM and Confluence API
- Error paths (API 5xx, LLM refusal, malformed JSON)
- Progress bars (`rich`)
- Tests on fixture XHTML

**Total: ~7.5 days focused work.** (Down from 8–9 in the multi-source plan — ADO adapter removed.)

---

## 11. Open decisions

### 11.1 Images
External URLs for v1. Break offline, but don't bloat the repo. Revisit if images are frequently referenced as substance.

### 11.2 Page size
Cap entity pages at ~3,000 words. If exceeded, synthesiser splits (e.g., `kubernetes.md` → `kubernetes.md` + `kubernetes-networking.md`).

### 11.3 Human review
Auto-commit for v1. Weekly git-diff review is the governance process. Move to PRs if trust issues emerge.

### 11.4 Model choice
Sonnet for router, extractor, synthesiser (volume + cost). Opus only for lint, where detecting subtle contradictions matters.

### 11.5 Compile-back governance
Valuable agent answers re-enter via the full pipeline — treated like any other source. Keeps provenance and dedup consistent.

---

## 12. Success criteria

1. **Coverage:** top 50 most-referenced entities in the configured spaces each have a wiki page.
2. **Freshness:** no wiki page more than 7 days behind its Confluence source.
3. **Accuracy:** 20-claim spot-check traces back to valid Confluence pages via provenance.
4. **Speed:** wiki-answered questions return in <3s; live-fallback in 10–15s.
5. **Compounding:** after 4 weeks, ≥10 entity pages synthesise from 3+ Confluence pages — answers no single page contains.

---

## 13. What's deferred (explicitly)

- **Azure DevOps Wiki adapter** — `Source` ABC is the extension point. Add when v1 is stable.
- **Slack / Notion / SharePoint adapters** — same extension point.
- **PR-based review flow** — auto-commit is enough while the wiki is small and trust is being built.
- **Semantic search over the wiki** — `index.md` + `[[links]]` is sufficient while the corpus is <200 pages. Revisit with embeddings if scale demands it.
