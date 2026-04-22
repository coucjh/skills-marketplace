# Confluence Wiki Compiler

LLM-maintained wiki compiled from Confluence Cloud. An entity-centric markdown knowledge base with inline provenance, consumed by the `confluence-qa` skill for agent Q&A.

See `../confluence-wiki-plan.md` for the full design.

## Setup

```bash
cp .env.example .env
# Fill in the vars for whichever source you use (see below), plus ANTHROPIC_API_KEY
make install
```

### Pick a source

Two sources ship. Exactly one should have `enabled: true` in `config.yaml`:

| Source block | When to use | Auth | Discovery |
|---|---|---|---|
| `sources.confluence` | Atlassian Confluence Cloud (SaaS) | Email + API token (HTTP Basic) | CQL by space key |
| `sources.confluence_server` | Confluence Server / Data Center (on-prem, internal) | Personal Access Token (Bearer) | Tree walk from `root_page_ids` |

The pipeline below (router → extractor → wiki cards → skills) is identical for either. Only the data-fetch layer differs.

**For Server / DC:** the adapter reuses a sync `requests`-based client (bundled in `wiki_compiler/sources/_server_client.py`, adapted from an internal integration) behind an `asyncio.to_thread` wrapper. Supports SSL with a corporate CA bundle via `CONFLUENCE_SSL_VERIFY=/path/to/ca.pem`.

## Commands

Every command runs `.venv/bin/wiki-compiler …` under the hood. The Makefile wraps the common ones so you don't need to remember paths or flags.

### Sanity checks

| Makefile | Direct | What it does |
|---|---|---|
| `make ping` | `.venv/bin/wiki-compiler ping` | One API call to verify auth + URL. ~1s. |
| `make stats` | `.venv/bin/wiki-compiler stats --limit 10000` | Count pages per configured space. |
| `make stats-small` | `.venv/bin/wiki-compiler stats --limit 100` | Fast preview — caps at 100 pages per space. |

### Compile pipeline

| Makefile | Direct | What it does |
|---|---|---|
| `make estimate` | `.venv/bin/wiki-compiler estimate --limit 100` | Project token use + cost for a compile. Caps listing at 100 so it's fast. |
| `make compile` | `.venv/bin/wiki-compiler compile --limit 10 --incremental` | Incremental compile of up to 10 pages from config-selected spaces. |
| `make compile-full` | `.venv/bin/wiki-compiler compile --limit 10 --full` | Same but reprocesses even unchanged pages. |
| `make compile-id ID=N` | `.venv/bin/wiki-compiler compile --id N --full` | Compile one specific Confluence page by ID. |
| `make compile-space SPACE=KEY` | `.venv/bin/wiki-compiler compile --spaces KEY --limit 10 --incremental` | Compile from a specific space (overrides config). |
| `make dry-run ID=N` | `.venv/bin/wiki-compiler ingest-page --id N --dry-run` | Route + extract against one page, print result, don't write. |

### Wiki inspection

| Makefile | Direct | What it does |
|---|---|---|
| `make lint` | `.venv/bin/wiki-compiler lint` | Check for broken `[[links]]`, orphans, `[CONFLICT]` markers, single-source pages, stale cards. Exit 1 on issues. |
| `make preview ID=N` | `.venv/bin/wiki-compiler ingest-page --id N` | Convert one Confluence page's XHTML to markdown and print it (no LLM calls). |

### Development

| Makefile | Direct | What it does |
|---|---|---|
| `make test` | `.venv/bin/pytest -q --tb=short --no-header` | Run tests with context-efficient output. |
| `make test-full` | `.venv/bin/pytest -vv --tb=long` | Full verbose output for debugging a failure. |
| `make test-quiet` | `.venv/bin/pytest -q --tb=no` | Pass/fail counts only. |
| `make clean` | `rm -rf wiki/` | Delete compiled wiki output. Does NOT touch Confluence. |
| `make install` | `pip install -e ".[dev]"` | Install the package + dev deps into `.venv`. |
| `make help` | | List all Makefile targets. |

## Typical workflows

**First-time setup:**
```bash
make install
make ping              # confirms auth works
make estimate          # see projected cost before committing
make compile-id ID=594870325   # compile one page as a smoke test
make lint              # inspect what you built
```

**Add new content from a specific page:**
```bash
make compile-id ID=1560674321
make lint
```

**Batch-compile from a space:**
```bash
make compile-space SPACE=HB    # compiles 10 pages from HB (incremental)
```

**Iterate on a single page without writing:**
```bash
make dry-run ID=594870325      # routes + extracts, prints result, writes nothing
```

## Wiki layout

Each compile produces markdown cards under `wiki/` organised by entity type:

```
wiki/
├── entities/<slug>/<source-id>.md     # "things": services, tools, policies
├── topics/<slug>/<source-id>.md       # cross-cutting subjects: ADRs, playbooks
├── references/<slug>/<source-id>.md   # operational: runbooks, how-tos
├── index.md                           # auto-generated master table
├── log.md                             # compile history
└── compile_state.json                 # per-source version tracking
```

Multiple Confluence pages about the same entity produce multiple cards under one slug directory — that's the compounding mechanic. Agents synthesise at query time by reading all cards for a slug.

You can browse the wiki directly, or point **Obsidian** at the `wiki/` folder — it natively renders `[[slug]]` links and shows the entity graph.

## Status

| Phase | Status |
|---|---|
| 1 — Foundation | complete |
| 2 — Router + extractor | complete |
| 3 — Wiki output (additive cards) | complete |
| 4 — Lint + incremental | complete |
| 5 — Skill integration | complete |
| 6 — Hardening | optional polish |

**MVP shipped.** Remaining work (Phase 6) is performance/UX polish: page-level parallelism in compile, richer progress bars, more XHTML fixture tests, graph-export command.
