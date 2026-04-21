---
name: confluence-qa
description: Answer questions about internal company docs using the compiled wiki. Use for policies, runbooks, benefits, org knowledge, team/service docs. Trigger keywords - confluence, wiki, runbook, spec, docs, policy, benefits, "what does X say about", "who owns", "find the page on".
allowed-tools: Read, Glob, Grep
---

# Confluence Q&A — Wiki-only

Answer questions by reading the compiled wiki at `confluence-wiki/wiki/`. Each entity has its own directory under `entities/`, `topics/`, or `references/` containing one or more cards — structured extractions from individual Confluence pages, with inline `[[slug]]` cross-links.

## Workflow

1. **Check the wiki exists.** Look for `confluence-wiki/wiki/index.md`. If missing, tell the user no wiki is built and point them to `make compile`.

2. **Find candidate slugs via `index.md`.** Read it; match the user's question to entries in the Entities / Topics / References tables. Use `Grep` against `wiki/**/*.md` for keywords if the index doesn't obviously match.

3. **Read matching cards.** For each candidate slug, read every card in its directory (e.g. `wiki/entities/<slug>/*.md`). Synthesise across multiple cards when a slug is multi-sourced.

4. **Flag staleness.** Each card's frontmatter has `last_verified` (when the source Confluence page was last modified). If the newest card is >90 days old and the question is time-sensitive, tell the user the answer may be out of date and suggest `make compile-id ID=<source_id>` to refresh.

## Answer format

- Lead with the direct answer in 1–3 sentences.
- Cite each card used: `[[slug]] (source: confluence/SPACE/123456, verified YYYY-MM-DD)`.
- If multiple cards under one slug disagreed, surface the contradiction — don't silently pick one.

## If the wiki doesn't have the answer

Say so explicitly. Suggest one of:
- Compile a candidate Confluence page: `make compile-id ID=<n>` (if you know it)
- Broaden the keyword and re-search
- Check with a human — the page may not be in Confluence yet

Do **not** invent an answer or fall back to external sources.

## Guardrails

- Read-only. Never create/update/delete Confluence pages.
- `[CONFLICT]` markers mean unresolved contradictions — surface them, don't resolve silently.
- Do not guess slugs that aren't in `index.md` — missing really is missing.
