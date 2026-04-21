from __future__ import annotations

from pathlib import Path

from ..llm.client import LLMCallResult, LLMClient
from ..models import RouterDecision, SourcePage, WikiIndexSummary

_SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "router.md").read_text()


DEFAULT_ROUTER_MODEL = "claude-haiku-4-5"


async def route(
    page: SourcePage,
    index: WikiIndexSummary,
    *,
    client: LLMClient,
    model: str = DEFAULT_ROUTER_MODEL,
) -> LLMCallResult[RouterDecision]:
    user = _build_user_prompt(page, index)
    return await client.parse(
        system=_SYSTEM_PROMPT,
        user=user,
        output_type=RouterDecision,
        model=model,
    )


def _build_user_prompt(page: SourcePage, index: WikiIndexSummary) -> str:
    labels = ", ".join(page.labels) if page.labels else "(none)"
    return (
        "SOURCE PAGE\n"
        "===========\n\n"
        f"Title: {page.title}\n"
        f"URL: {page.url}\n"
        f"Space: {page.space}\n"
        f"Labels: {labels}\n"
        "\n"
        "Body:\n"
        "-----\n"
        f"{page.body_markdown}\n"
        "\n"
        "CURRENT WIKI INDEX\n"
        "==================\n\n"
        f"{index.render()}\n"
        "\n"
        "Decide how to route this page into the wiki."
    )
