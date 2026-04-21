from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")


def _substitute_env(value: Any) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            var = match.group(1)
            resolved = os.environ.get(var)
            if resolved is None:
                raise ValueError(f"Missing environment variable: {var}")
            return resolved
        return _ENV_PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {k: _substitute_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_env(v) for v in value]
    return value


@dataclass
class ConfluenceConfig:
    url: str
    email: str
    api_token: str
    spaces: list[str]


@dataclass
class WikiConfig:
    output_dir: Path
    auto_commit: bool = True
    commit_message_prefix: str = "wiki: "


@dataclass
class LLMConfig:
    model: str
    max_concurrent_calls: int = 5
    max_tokens_per_call: int = 4096


@dataclass
class PipelineConfig:
    max_entities_per_source_page: int = 5
    max_wiki_pages_per_ingest: int = 10
    skip_labels: list[str] = field(default_factory=list)
    conflict_strategy: str = "keep_both"


@dataclass
class Config:
    wiki: WikiConfig
    llm: LLMConfig
    pipeline: PipelineConfig
    confluence: ConfluenceConfig

    @classmethod
    def load(cls, path: Path) -> "Config":
        with path.open() as f:
            raw = yaml.safe_load(f)
        resolved = _substitute_env(raw)

        wiki_raw = resolved["wiki"]
        return cls(
            wiki=WikiConfig(
                output_dir=Path(wiki_raw["output_dir"]),
                auto_commit=wiki_raw.get("auto_commit", True),
                commit_message_prefix=wiki_raw.get("commit_message_prefix", "wiki: "),
            ),
            llm=LLMConfig(**resolved["llm"]),
            pipeline=PipelineConfig(**resolved["pipeline"]),
            confluence=ConfluenceConfig(**resolved["sources"]["confluence"]),
        )
