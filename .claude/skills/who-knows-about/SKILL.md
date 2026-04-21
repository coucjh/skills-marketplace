---
name: who-knows-about
description: Find people / teams / owners for a given entity in the compiled wiki by traversing relationship edges. Trigger keywords - who knows about, who owns, who manages, who maintains, who leads, who is responsible for, point of contact, expert on.
allowed-tools: Read, Glob, Grep
---

# Who knows about X

Given an entity, walk the wiki relationship graph to return the people / teams likely to know about it.

## Workflow

1. **Identify the target slug.** Match the user's question against `confluence-wiki/wiki/index.md`. If the topic doesn't map to a single slug, `Grep` the wiki for keywords to find candidates. If multiple slugs match, run the workflow against each and combine.

2. **Read the target's cards** in its slug directory and extract any relationships whose `kind` is one of:
   `owned_by`, `managed_by`, `maintained_by`, `led_by`, `supported_by`, `has_member`, `championed_by`, `sponsored_by`, `authored_by`, `reports_to`, `responsible_for`, `contact`, `expert`.
   The `→ [[target]]` in each matching line is a candidate person/team.

3. **Also Grep *other* cards** for relationships pointing *to* this slug with those verbs — e.g. `Grep -n "→ \[\[<target-slug>\]\]" wiki/**/*.md` then filter the kinds. This catches cases where a person's card says "manages X" rather than X's card saying "managed by person".

4. **Resolve each candidate.** For every person/team slug you found:
   - If that slug has its own directory in the wiki, read its cards — surface role/title if present.
   - If it doesn't (most person slugs currently don't), note the slug as-is and cite the source card that mentioned them.

5. **Rank weakly.** Order candidates by relationship strength: `owned_by` / `managed_by` / `led_by` > `maintained_by` / `supported_by` > `has_member` / `references`.

## Answer format

```
For [[<target-slug>]], these people/teams appear in the wiki:

- **<name or slug>** — <kind>, per [[<source-slug>]] (source: confluence/X/N, verified YYYY-MM-DD)
  > <the description line from the relationship>
- …

If no matches: "No ownership relationships found for [[<slug>]] in the wiki. Either the source page didn't identify an owner, or the page hasn't been compiled. Try: `make compile-id ID=<n>` on a page that mentions ownership."
```

## Guardrails

- **Don't invent contacts.** If the wiki doesn't say who owns something, say so — don't guess from email domains, file paths, or prior knowledge.
- **Flag stale evidence.** If the newest supporting card is >90 days old, note it: "verification from YYYY-MM-DD; team may have changed."
- **Surface multiple owners.** If ownership relationships disagree across cards, return all candidates — don't silently pick one.
- **Read-only.** This skill never modifies the wiki.
