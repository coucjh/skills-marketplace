from __future__ import annotations

from pathlib import Path

from ..llm.client import LLMCallResult, LLMClient
from ..models import EntityExtraction, SourcePage

_SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "extractor.md").read_text()


async def extract(
    page: SourcePage,
    entity_slug: str,
    *,
    client: LLMClient,
) -> LLMCallResult[EntityExtraction]:
    user = _build_user_prompt(page, entity_slug)
    return await client.parse(
        system=_SYSTEM_PROMPT,
        user=user,
        output_type=EntityExtraction,
    )


def _build_user_prompt(page: SourcePage, entity_slug: str) -> str:
    return (
        f'ENTITY: "{entity_slug}"\n\n'
        "SOURCE PAGE\n"
        "===========\n\n"
        f"Title: {page.title}\n"
        f"URL: {page.url}\n"
        "\n"
        "Body:\n"
        "-----\n"
        f"{page.body_markdown}\n"
        "\n"
        f'Extract structured facts and relationships about "{entity_slug}".'
    )
