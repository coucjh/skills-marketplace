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
    enabled: bool = True


@dataclass
class ConfluenceServerConfig:
    url: str
    bearer_token: str
    root_page_ids: list[str]
    ssl_verify: bool | str = True
    max_depth: int | None = None
    enabled: bool = False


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
    confluence: ConfluenceConfig | None = None
    confluence_server: ConfluenceServerConfig | None = None

    def active_source(self) -> str:
        """Return the key of the enabled source. Errors if ambiguous or absent."""
        enabled = [
            name for name, cfg in (
                ("confluence", self.confluence),
                ("confluence_server", self.confluence_server),
            )
            if cfg is not None and cfg.enabled
        ]
        if len(enabled) == 0:
            raise ValueError(
                "No source enabled. Set `enabled: true` on one of "
                "`sources.confluence` or `sources.confluence_server` in config.yaml."
            )
        if len(enabled) > 1:
            raise ValueError(
                f"Multiple sources enabled: {enabled}. Exactly one must be enabled."
            )
        return enabled[0]

    @classmethod
    def load(cls, path: Path) -> "Config":
        with path.open() as f:
            raw = yaml.safe_load(f)
        resolved = _substitute_env(raw)

        wiki_raw = resolved["wiki"]
        sources_raw = resolved.get("sources", {})

        confluence_cfg = None
        if "confluence" in sources_raw:
            confluence_cfg = ConfluenceConfig(**sources_raw["confluence"])

        server_cfg = None
        if "confluence_server" in sources_raw:
            server_cfg = ConfluenceServerConfig(
                **_normalise_server_block(sources_raw["confluence_server"])
            )

        return cls(
            wiki=WikiConfig(
                output_dir=Path(wiki_raw["output_dir"]),
                auto_commit=wiki_raw.get("auto_commit", True),
                commit_message_prefix=wiki_raw.get("commit_message_prefix", "wiki: "),
            ),
            llm=LLMConfig(**resolved["llm"]),
            pipeline=PipelineConfig(**resolved["pipeline"]),
            confluence=confluence_cfg,
            confluence_server=server_cfg,
        )


def _normalise_server_block(block: dict) -> dict:
    """Coerce ssl_verify from 'true'/'false'/<path> into bool or str."""
    normalised = dict(block)
    raw = normalised.get("ssl_verify", True)
    if isinstance(raw, bool):
        normalised["ssl_verify"] = raw
    elif isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered == "true":
            normalised["ssl_verify"] = True
        elif lowered == "false":
            normalised["ssl_verify"] = False
        else:
            # Treat any other string as a path to a CA bundle.
            normalised["ssl_verify"] = raw.strip()
    return normalised
