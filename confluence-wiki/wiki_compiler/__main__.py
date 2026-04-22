from __future__ import annotations

import asyncio
from pathlib import Path

import click
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from .config import Config
from .llm.client import LLMClient, TokenUsage
from .models import (
    EntityCreate,
    EntityExtraction,
    ExtractionCardMeta,
    RouterDecision,
    SourcePage,
    WikiIndexEntry,
    WikiIndexSummary,
)
from .pipeline.extractor import extract as extract_entity
from .pipeline.router import DEFAULT_ROUTER_MODEL, route as route_page
from .sources import Source, make_source
from .wiki import (
    CompileState,
    append_log_entry,
    iter_entity_slugs,
    lint as lint_wiki,
    list_cards_for_slug,
    write_extraction_card,
)
from .wiki.index import write_index
from .wiki.log import LogEntry

# Load .env from CWD or any ancestor so `wiki-compiler` works without an
# interactive shell having `direnv`/`dotenv` pre-loaded.
load_dotenv()

_DEFAULT_CONFIG = Path("config.yaml")
console = Console()


@click.group()
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=_DEFAULT_CONFIG,
    show_default=True,
    help="Path to config.yaml.",
)
@click.pass_context
def cli(ctx: click.Context, config_path: Path) -> None:
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path


def _load_config(ctx: click.Context) -> Config:
    path: Path = ctx.obj["config_path"]
    if not path.exists():
        raise click.UsageError(f"Config file not found: {path}")
    return Config.load(path)


@cli.command()
@click.pass_context
def ping(ctx: click.Context) -> None:
    """Make one Confluence API call to verify auth + URL."""
    cfg = _load_config(ctx)
    asyncio.run(_run_ping(cfg))


@cli.command()
@click.option(
    "--limit",
    "max_pages",
    type=int,
    default=10_000,
    show_default=True,
    help="Cap pages counted per space. Use 0 for no cap.",
)
@click.pass_context
def stats(ctx: click.Context, max_pages: int) -> None:
    """Show page counts per configured space."""
    cfg = _load_config(ctx)
    asyncio.run(_run_stats(cfg, max_pages=max_pages or None))


@cli.command("ingest-page")
@click.option("--id", "page_id", required=True, help="Confluence page ID (raw numeric or composite).")
@click.option("--output", "output_path", type=click.Path(path_type=Path), help="Write to file instead of stdout.")
@click.option("--no-metadata", is_flag=True, help="Skip the YAML frontmatter block.")
@click.option(
    "--dry-run",
    is_flag=True,
    help="Run router + extractor and print decisions. No wiki writes.",
)
@click.pass_context
def ingest_page(
    ctx: click.Context,
    page_id: str,
    output_path: Path | None,
    no_metadata: bool,
    dry_run: bool,
) -> None:
    """Fetch one Confluence page, convert to markdown, and optionally run the pipeline.

    Default mode prints the converted markdown (useful for eyeballing the
    converter). With --dry-run, runs the router + extractor against the page
    and prints their structured decisions without writing anything to disk.
    """
    cfg = _load_config(ctx)
    if dry_run:
        asyncio.run(_run_dry_run(cfg, page_id))
    else:
        asyncio.run(_run_ingest_page(cfg, page_id, output_path, include_metadata=not no_metadata))


def _default_spaces(cfg: Config) -> list[str]:
    """For Cloud, returns configured space keys. For Server, returns the root
    page IDs (used as display labels only — the Server adapter ignores the arg).
    """
    active = cfg.active_source()
    if active == "confluence":
        return list(cfg.confluence.spaces)
    return list(cfg.confluence_server.root_page_ids)


async def _list_pages_for_source(
    source: Source,
    cfg: Config,
    *,
    max_pages: int | None = None,
    on_progress=None,
):
    """Discovery is source-shape-dependent: Cloud uses spaces, Server walks a tree."""
    active = cfg.active_source()
    if active == "confluence":
        summaries: list = []
        for space in cfg.confluence.spaces:
            summaries.extend(
                await source.list_pages(
                    [space], max_pages=max_pages, on_progress=on_progress
                )
            )
            if max_pages is not None and len(summaries) >= max_pages:
                return summaries[:max_pages]
        return summaries
    # confluence_server — spaces arg is ignored by that adapter
    return await source.list_pages(max_pages=max_pages, on_progress=on_progress)


async def _run_ping(cfg: Config) -> None:
    import httpx

    active = cfg.active_source()

    async with make_source(cfg) as source:
        if active == "confluence":
            # Cloud: one CQL search against the first configured space
            space = cfg.confluence.spaces[0] if cfg.confluence.spaces else None
            if space is None:
                console.print("[yellow]No spaces configured; pinging without a space filter.[/yellow]")
                cql = "type = page"
            else:
                cql = f'space = "{space}" AND type = page'
            try:
                response = await source._client.get(  # noqa: SLF001 — quick diagnostic
                    "/wiki/rest/api/content/search",
                    params={"cql": cql, "limit": 1},
                )
            except httpx.HTTPError as exc:
                console.print(f"[red]Network error:[/red] {exc}")
                raise SystemExit(1)
            if response.status_code != 200:
                console.print(
                    f"[red]HTTP {response.status_code}[/red] on {response.request.url}\n"
                    f"{response.text[:300]}"
                )
                raise SystemExit(1)
            payload = response.json()
            total = payload.get("totalSize") or payload.get("size") or "?"
            console.print(f"[green]OK[/green] — {response.request.url}")
            console.print(f"Space [cyan]{space}[/cyan]: at least [bold]{total}[/bold] page(s) reachable.")

        else:  # confluence_server
            root_ids = cfg.confluence_server.root_page_ids
            if not root_ids:
                console.print("[red]No root_page_ids configured for confluence_server.[/red]")
                raise SystemExit(1)
            root_id = root_ids[0]
            try:
                page = await source.get_page(root_id)
            except Exception as exc:
                console.print(f"[red]Error fetching root page {root_id}:[/red] {exc}")
                raise SystemExit(1)
            console.print(f"[green]OK[/green] — {source._base_url}/rest/api/content/{root_id}")  # noqa: SLF001
            console.print(
                f"Root page [cyan]{root_id}[/cyan]: [bold]{page.title}[/bold] "
                f"(space: {page.space}, version: {page.version})"
            )


async def _run_stats(cfg: Config, *, max_pages: int | None) -> None:
    results: list[tuple[str, int | str, bool]] = []  # (label, count, hit_cap)
    active = cfg.active_source()

    async with make_source(cfg) as source:
        if active == "confluence":
            iter_labels = list(cfg.confluence.spaces)
            label_kind = "Space"
            for space in iter_labels:
                with console.status(f"[cyan]Listing {space}[/cyan] — 0 pages", spinner="dots") as status:
                    def report(count: int, space=space, status=status) -> None:
                        status.update(f"[cyan]Listing {space}[/cyan] — {count} pages")
                    try:
                        summaries = await source.list_pages(
                            [space],
                            max_pages=max_pages,
                            on_progress=report,
                        )
                    except Exception as exc:
                        results.append((space, f"[red]error: {exc}[/red]", False))
                        continue
                hit_cap = max_pages is not None and len(summaries) >= max_pages
                results.append((space, len(summaries), hit_cap))
        else:  # confluence_server
            label_kind = "Root"
            roots_label = ", ".join(cfg.confluence_server.root_page_ids)
            with console.status(f"[cyan]Walking tree[/cyan] from {roots_label} — 0 pages", spinner="dots") as status:
                def report(count: int, status=status) -> None:
                    status.update(f"[cyan]Walking tree[/cyan] — {count} pages")
                try:
                    summaries = await source.list_pages(
                        max_pages=max_pages, on_progress=report
                    )
                except Exception as exc:
                    results.append((roots_label, f"[red]error: {exc}[/red]", False))
                    summaries = []
                else:
                    hit_cap = max_pages is not None and len(summaries) >= max_pages
                    results.append((roots_label, len(summaries), hit_cap))

    cap_note = f" (cap: {max_pages:,})" if max_pages is not None else ""
    table = Table(title=f"Confluence coverage{cap_note}")
    table.add_column(label_kind, style="cyan")
    table.add_column("Pages", justify="right")
    total = 0
    any_capped = False
    for space, count, hit_cap in results:
        display = f"{count}+" if hit_cap else str(count)
        table.add_row(space, display)
        if isinstance(count, int):
            total += count
        any_capped = any_capped or hit_cap
    table.add_section()
    total_display = f"{total}+" if any_capped else str(total)
    table.add_row("[bold]Total[/bold]", f"[bold]{total_display}[/bold]")
    console.print(table)
    if any_capped:
        console.print(
            "[yellow]Some spaces hit the cap — true count may be higher. "
            "Re-run with --limit 0 for full counts.[/yellow]"
        )


async def _run_ingest_page(
    cfg: Config,
    page_id: str,
    output_path: Path | None,
    *,
    include_metadata: bool,
) -> None:
    async with make_source(cfg) as source:
        page = await source.get_page(page_id)

    parts: list[str] = []
    if include_metadata:
        parts.append(_frontmatter(page))
    parts.append(page.body_markdown)
    output = "\n".join(parts)

    if output_path is not None:
        output_path.write_text(output)
        console.print(f"[green]Wrote[/green] {output_path} ({len(output)} chars)")
    else:
        # Write to stdout without Rich markup interpretation so the markdown is
        # faithfully rendered (no accidental ansi from e.g. [square-brackets]).
        click.echo(output)


def _frontmatter(page) -> str:
    labels = ", ".join(page.labels) if page.labels else ""
    lines = [
        "---",
        f"slug: confluence-{page.space.lower()}-{page.id.rsplit('/', 1)[-1]}",
        f"title: {page.title}",
        "type: entity",
        "sources:",
        f'  - id: "{page.id}"',
        f'    url: "{page.url}"',
        f'    title: "{page.title}"',
        f"    version: {page.version}",
        f'    last_verified: "{page.last_modified.isoformat()}"',
    ]
    if labels:
        lines.append(f"labels: [{labels}]")
    if page.internal_link_ids:
        lines.append(f"internal_link_ids: {page.internal_link_ids}")
    lines.append("---")
    return "\n".join(lines)


@cli.command()
@click.option("--stale-days", type=int, default=7, show_default=True, help="Pages older than this are flagged stale.")
@click.pass_context
def lint(ctx: click.Context, stale_days: int) -> None:
    """Health-check the compiled wiki."""
    cfg = _load_config(ctx)
    findings = lint_wiki(cfg.wiki.output_dir, stale_after_days=stale_days)
    _print_lint_findings(findings)
    if findings.issue_count > 0:
        raise SystemExit(1)


@cli.command()
@click.option("--spaces", "spaces", default=None, help="Comma-separated spaces (overrides config).")
@click.option("--incremental/--full", default=True, help="Only price unprocessed / changed pages.")
@click.option(
    "--limit",
    "max_pages",
    type=int,
    default=10_000,
    show_default=True,
    help="Cap pages listed per space. Use 0 for no cap.",
)
@click.pass_context
def estimate(
    ctx: click.Context,
    spaces: str | None,
    incremental: bool,
    max_pages: int,
) -> None:
    """Estimate LLM token + cost for a (full or incremental) compile."""
    cfg = _load_config(ctx)
    selected = [s.strip() for s in spaces.split(",")] if spaces else _default_spaces(cfg)
    asyncio.run(
        _run_estimate(
            cfg,
            spaces=selected,
            incremental=incremental,
            max_pages=max_pages or None,
        )
    )


@cli.command()
@click.option("--spaces", "spaces", default=None, help="Comma-separated spaces (overrides config).")
@click.option("--limit", "limit", type=int, default=None, help="Max source pages to process.")
@click.option("--id", "page_ids", multiple=True, help="Process specific page IDs (repeatable). Bypasses --spaces.")
@click.option("--incremental/--full", default=True, help="Skip pages whose Confluence version hasn't changed.")
@click.pass_context
def compile(
    ctx: click.Context,
    spaces: str | None,
    limit: int | None,
    page_ids: tuple[str, ...],
    incremental: bool,
) -> None:
    """End-to-end compile: list pages → route → extract → write wiki cards."""
    cfg = _load_config(ctx)
    selected_spaces = [s.strip() for s in spaces.split(",")] if spaces else _default_spaces(cfg)
    asyncio.run(
        _run_compile(
            cfg,
            spaces=selected_spaces,
            limit=limit,
            incremental=incremental,
            explicit_page_ids=list(page_ids) or None,
        )
    )


async def _run_compile(
    cfg: Config,
    *,
    spaces: list[str],
    limit: int | None,
    incremental: bool,
    explicit_page_ids: list[str] | None = None,
) -> None:
    import os
    import time

    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]ANTHROPIC_API_KEY not set.[/red]")
        raise SystemExit(1)

    output_dir = cfg.wiki.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    state_path = output_dir / "compile_state.json"
    state = CompileState.load(state_path)

    llm = LLMClient(model=cfg.llm.model, max_concurrent=cfg.llm.max_concurrent_calls)
    totals = TokenUsage()
    started = time.monotonic()
    processed = 0
    skipped = 0
    llm_calls = 0
    updated: set[str] = set()
    created: set[str] = set()

    async with make_source(cfg) as source:
        if explicit_page_ids:
            # Skip CQL listing; fetch summaries directly from each ID.
            summaries = []
            for pid in explicit_page_ids:
                with console.status(f"[cyan]Fetching summary for {pid}…[/cyan]"):
                    page = await source.get_page(pid)
                # Reuse SourcePage fields as a minimal summary shape that
                # needs_processing / state recording understand.
                from .models import SourcePageSummary
                summaries.append(
                    SourcePageSummary(
                        id=page.id,
                        source_type=page.source_type,
                        title=page.title,
                        url=page.url,
                        space=page.space,
                        last_modified=page.last_modified,
                        version=page.version,
                        labels=page.labels,
                    )
                )
        else:
            with console.status("[cyan]Listing pages…[/cyan]"):
                summaries = await _list_pages_for_source(source, cfg, max_pages=limit)
            if limit is not None:
                summaries = summaries[:limit]

        console.print(f"[green]Found[/green] {len(summaries)} page(s) to consider.")

        for i, summary in enumerate(summaries, start=1):
            if incremental and not state.needs_processing(summary.id, summary.version):
                skipped += 1
                continue

            console.print(f"[dim]({i}/{len(summaries)})[/dim] [cyan]{summary.title}[/cyan]")
            with console.status("Fetching page…"):
                page = await source.get_page(summary.id)

            # Router — cheap Haiku classification
            with console.status(f"Routing with {DEFAULT_ROUTER_MODEL}…"):
                router_call = await route_page(page, _build_index_summary(output_dir), client=llm)
            llm_calls += 1
            totals.add(router_call.usage)
            decision: RouterDecision = router_call.output

            if decision.action == "skip":
                console.print(f"  [yellow]skip[/yellow] — {decision.skip_reason or decision.reasoning}")
                skipped += 1
                state.record(summary.id, summary.version, wiki_pages=[])
                continue

            # Targets: update_slugs + new creations (capped by config)
            targets: list[tuple[str, str]] = []  # (slug, type)
            existing_types = _existing_type_by_slug(output_dir)
            for slug in decision.update_slugs[: cfg.pipeline.max_wiki_pages_per_ingest]:
                type_ = existing_types.get(slug, "entity")
                targets.append((slug, type_))
            for new_page in decision.create[: cfg.pipeline.max_wiki_pages_per_ingest]:
                targets.append((new_page.slug, new_page.type))

            touched_slugs: list[str] = []

            for slug, type_ in targets:
                was_new = slug not in existing_types

                with console.status(f"Extracting facts for {slug}…"):
                    ext_call = await extract_entity(page, slug, client=llm)
                llm_calls += 1
                totals.add(ext_call.usage)
                extraction: EntityExtraction = ext_call.output

                related_from_rels = [
                    rel.related_entity for rel in extraction.relationships
                    if rel.related_entity and rel.related_entity != slug
                ]
                meta = ExtractionCardMeta(
                    slug=slug,
                    type=type_,  # type: ignore[arg-type]
                    category=extraction.category or "unknown",
                    confidence=extraction.confidence,
                    source_id=page.id,
                    source_url=page.url,
                    source_title=page.title,
                    source_version=page.version,
                    last_verified=page.last_modified,
                    related=sorted(set(related_from_rels)),
                )
                card_path = write_extraction_card(output_dir, meta, extraction)
                touched_slugs.append(slug)
                if was_new:
                    created.add(slug)
                    console.print(f"  [green]created[/green] {card_path.relative_to(output_dir)}")
                else:
                    updated.add(slug)
                    console.print(f"  [yellow]updated[/yellow] {card_path.relative_to(output_dir)}")

            state.record(summary.id, summary.version, wiki_pages=touched_slugs)
            processed += 1

    # Finalise
    write_index(output_dir)
    duration = time.monotonic() - started

    log_entry = LogEntry(
        source_description=f"Confluence/{','.join(spaces)} batch",
        processed=processed,
        updated_slugs=sorted(updated),
        created_slugs=sorted(created),
        skipped=skipped,
        llm_calls=llm_calls,
        input_tokens=totals.input_tokens + totals.cache_read_input_tokens + totals.cache_creation_input_tokens,
        output_tokens=totals.output_tokens,
        cost_usd=totals.cost_usd,
        duration_seconds=duration,
    )
    append_log_entry(output_dir, log_entry)

    from datetime import datetime as _dt
    state.last_compiled = _dt.utcnow().isoformat()
    state.save(state_path)
    await llm.aclose()

    console.print()
    console.print(
        f"[bold green]Compile complete.[/bold green] "
        f"processed={processed} updated={len(updated)} created={len(created)} skipped={skipped}"
    )
    _print_usage_summary(totals, cfg.llm.model)
    console.print(f"Wiki output: [cyan]{output_dir}[/cyan]")


def _existing_type_by_slug(output_dir) -> dict[str, str]:
    """Map existing entity slug → type by scanning card directories."""
    return {slug: type_ for type_, slug in iter_entity_slugs(output_dir)}


def _build_index_summary(output_dir) -> WikiIndexSummary:
    """Build a compact index view for the router — one entry per entity group."""
    pages: list[WikiIndexEntry] = []
    for type_, slug in iter_entity_slugs(output_dir):
        cards = list_cards_for_slug(output_dir, type_, slug)
        if not cards:
            continue
        # Use highest-confidence card's category and title-case slug as title.
        order = {"high": 0, "medium": 1, "low": 2}
        best = min(cards, key=lambda c: order.get(c.meta.confidence, 3))
        pages.append(
            WikiIndexEntry(
                slug=slug,
                title=slug.replace("-", " ").title(),
                type=type_,
                category=best.meta.category,
                source_count=len(cards),
            )
        )
    return WikiIndexSummary(pages=pages)


async def _run_dry_run(cfg: Config, page_id: str) -> None:
    import os

    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]ANTHROPIC_API_KEY not set in the environment.[/red]")
        raise SystemExit(1)

    async with make_source(cfg) as source:
        with console.status("[cyan]Fetching page from Confluence…[/cyan]"):
            page = await source.get_page(page_id)

    console.print(
        f"[green]Loaded[/green] {page.title} "
        f"([dim]{page.id}[/dim], {len(page.body_markdown)} chars of markdown)"
    )

    client = LLMClient(
        model=cfg.llm.model,
        max_concurrent=cfg.llm.max_concurrent_calls,
    )

    totals = TokenUsage()
    empty_index = WikiIndexSummary.empty()

    # --- Router ----------------------------------------------------------
    with console.status(f"[cyan]Routing via {cfg.llm.model}…[/cyan]"):
        try:
            router_result = await route_page(page, empty_index, client=client)
        except Exception as exc:
            console.print(f"[red]Router call failed:[/red] {exc}")
            await client.aclose()
            raise SystemExit(1)
    totals.add(router_result.usage)
    decision = router_result.output

    _print_router_decision(decision)

    # --- Extractor (per entity) -----------------------------------------
    entities_to_extract = decision.entities_mentioned[
        : cfg.pipeline.max_entities_per_source_page
    ]
    extractions: list[tuple[str, object]] = []
    if decision.action != "skip" and entities_to_extract:
        for slug in entities_to_extract:
            with console.status(f"[cyan]Extracting facts for[/cyan] {slug}…"):
                try:
                    result = await extract_entity(page, slug, client=client)
                except Exception as exc:
                    console.print(f"[red]Extractor failed for {slug}:[/red] {exc}")
                    continue
            totals.add(result.usage)
            extractions.append((slug, result.output))

    for slug, extraction in extractions:
        _print_extraction(slug, extraction)

    await client.aclose()

    _print_usage_summary(totals, cfg.llm.model)


def _print_router_decision(decision) -> None:
    from rich.panel import Panel
    from rich.text import Text

    color = {"create": "green", "update": "yellow", "skip": "red"}.get(decision.action, "white")
    header = f"[bold {color}]Router decision: {decision.action.upper()}[/bold {color}]"
    body = Text()
    body.append(f"Reasoning: {decision.reasoning}\n\n")
    if decision.update_slugs:
        body.append("Update slugs:\n", style="bold")
        for slug in decision.update_slugs:
            body.append(f"  • {slug}\n")
    if decision.create:
        body.append("Create pages:\n", style="bold")
        for new in decision.create:
            body.append(f"  • {new.slug}  [{new.type}]  — {new.title}\n")
    if decision.entities_mentioned:
        body.append("\nEntities mentioned: ", style="bold")
        body.append(", ".join(decision.entities_mentioned))
    if decision.skip_reason:
        body.append(f"\nSkip reason: {decision.skip_reason}")
    console.print(Panel(body, title=header, border_style=color))


def _print_extraction(slug: str, extraction) -> None:
    from rich.panel import Panel
    from rich.text import Text

    body = Text()
    body.append(f"Category: {extraction.category}\n")
    body.append(f"Confidence: {extraction.confidence}\n\n")
    if extraction.key_facts:
        body.append("Key facts:\n", style="bold")
        for fact in extraction.key_facts:
            body.append(f"  • {fact.fact}")
            if fact.context:
                body.append(f"  ({fact.context})", style="dim")
            body.append("\n")
    else:
        body.append("(no key facts extracted)\n", style="dim")
    if extraction.relationships:
        body.append("\nRelationships:\n", style="bold")
        for rel in extraction.relationships:
            body.append(f"  • {rel.kind} → {rel.related_entity}: {rel.description}\n")
    console.print(
        Panel(
            body,
            title=f"[bold cyan]Extraction: {slug}[/bold cyan]",
            border_style="cyan",
        )
    )


def _print_usage_summary(totals: TokenUsage, model: str) -> None:
    table = Table(title=f"Token usage (model: {model})")
    table.add_column("Metric")
    table.add_column("Tokens", justify="right")
    table.add_row("Input (uncached)", f"{totals.input_tokens:,}")
    table.add_row("Output", f"{totals.output_tokens:,}")
    table.add_row("Cache writes", f"{totals.cache_creation_input_tokens:,}")
    table.add_row("Cache reads", f"{totals.cache_read_input_tokens:,}")
    table.add_section()
    table.add_row(
        "[bold]Estimated cost[/bold]",
        f"[bold]${totals.cost_usd:.4f}[/bold]",
    )
    console.print(table)


def _print_lint_findings(findings) -> None:
    table = Table(
        title=f"Wiki lint — {findings.total_groups} entity group(s), {findings.total_cards} card(s)"
    )
    table.add_column("Check")
    table.add_column("Count", justify="right")
    table.add_row("Broken \\[\\[links]]", str(len(findings.broken_links)))
    table.add_row("Orphans (no inbound links)", str(len(findings.orphans)))
    table.add_row("Unresolved [CONFLICT]", str(len(findings.conflicts)))
    table.add_row("Single-source pages", str(len(findings.single_source)))
    table.add_row("Stale pages", str(len(findings.stale)))
    console.print(table)

    if findings.broken_links:
        console.print("\n[bold yellow]Broken \\[\\[links]][/bold yellow]")
        for slug, referrers in sorted(findings.broken_links.items()):
            console.print(f"  [cyan]{slug}[/cyan] — referenced from: {', '.join(referrers)}")

    if findings.orphans:
        console.print("\n[bold yellow]Orphans[/bold yellow] (no inbound wiki links)")
        for slug in findings.orphans:
            console.print(f"  [cyan]{slug}[/cyan]")

    if findings.conflicts:
        console.print("\n[bold red]Unresolved [CONFLICT] markers[/bold red]")
        for slug, snippet in findings.conflicts:
            console.print(f"  [cyan]{slug}[/cyan]: {snippet}")

    if findings.single_source:
        console.print("\n[bold yellow]Single-source pages[/bold yellow] (low confidence)")
        for slug in findings.single_source:
            console.print(f"  [cyan]{slug}[/cyan]")

    if findings.stale:
        console.print("\n[bold yellow]Stale pages[/bold yellow]")
        for slug, days in findings.stale:
            console.print(f"  [cyan]{slug}[/cyan] — {days}d since last compile")

    if findings.issue_count == 0:
        console.print("[green]\nNo issues found.[/green]")


# ------------------------------------------------------------------------- #
# Estimate — project token/cost for an upcoming compile.                     #
# ------------------------------------------------------------------------- #

# Conservative heuristics from the plan (§3.6). Per source page:
# - Router: 1 LLM call, ~3k tokens
# - Extractor: 1-3 calls, ~2k tokens each
# - Synthesiser: 1-3 calls, ~4k tokens each
# Use midpoints for the estimate.
_ESTIMATE_CALLS_PER_PAGE = 5        # 1 router + 2 extractor + 2 synthesiser
_ESTIMATE_TOKENS_PER_PAGE = 20_000  # midpoint of the plan's 15k-25k range
# Rough 80/20 input/output split — conservative; caching would reduce further.
_ESTIMATE_INPUT_FRACTION = 0.8


async def _run_estimate(
    cfg: Config,
    *,
    spaces: list[str],
    incremental: bool,
    max_pages: int | None,
) -> None:
    from .llm.client import _PRICING_USD_PER_MTOK

    output_dir = cfg.wiki.output_dir
    state_path = output_dir / "compile_state.json"
    state = CompileState.load(state_path) if state_path.exists() else CompileState()

    active = cfg.active_source()
    async with make_source(cfg) as source:
        summaries = []
        if active == "confluence":
            for space in spaces:
                with console.status(f"[cyan]Listing {space}[/cyan] — 0 pages", spinner="dots") as status:
                    def report(count: int, space=space, status=status) -> None:
                        status.update(f"[cyan]Listing {space}[/cyan] — {count} pages")
                    summaries.extend(
                        await source.list_pages([space], max_pages=max_pages, on_progress=report)
                    )
        else:  # confluence_server
            with console.status("[cyan]Walking page tree[/cyan] — 0 pages", spinner="dots") as status:
                def report(count: int, status=status) -> None:
                    status.update(f"[cyan]Walking page tree[/cyan] — {count} pages")
                summaries.extend(
                    await source.list_pages(max_pages=max_pages, on_progress=report)
                )

    total_pages = len(summaries)
    if incremental:
        needs = [s for s in summaries if state.needs_processing(s.id, s.version)]
    else:
        needs = summaries

    calls = len(needs) * _ESTIMATE_CALLS_PER_PAGE
    tokens = len(needs) * _ESTIMATE_TOKENS_PER_PAGE
    input_tokens = int(tokens * _ESTIMATE_INPUT_FRACTION)
    output_tokens = tokens - input_tokens
    cost = (
        input_tokens * _PRICING_USD_PER_MTOK["input"]
        + output_tokens * _PRICING_USD_PER_MTOK["output"]
    ) / 1_000_000

    mode = "incremental" if incremental else "full"
    table = Table(title=f"Compile estimate ({mode}, model: {cfg.llm.model})")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Spaces", ", ".join(spaces) or "—")
    table.add_row("Pages discovered", f"{total_pages:,}")
    table.add_row("Pages to process", f"{len(needs):,}")
    if incremental:
        table.add_row("Already up-to-date", f"{total_pages - len(needs):,}")
    table.add_row("Estimated LLM calls", f"{calls:,}")
    table.add_row("Estimated tokens", f"{tokens:,}")
    table.add_section()
    table.add_row("[bold]Estimated cost[/bold]", f"[bold]${cost:.2f}[/bold]")
    console.print(table)
    console.print("[dim]Estimates assume no prompt caching. Actual cost may be lower.[/dim]")


if __name__ == "__main__":
    cli()
