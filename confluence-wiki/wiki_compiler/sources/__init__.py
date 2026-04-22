from .base import Source
from .confluence import ConfluenceSource
from .confluence_server import ConfluenceServerSource

__all__ = ["Source", "ConfluenceSource", "ConfluenceServerSource"]


def make_source(cfg) -> Source:
    """Build whichever source is enabled in the config.

    Raises if neither or both sources are enabled.
    """
    active = cfg.active_source()
    if active == "confluence":
        return ConfluenceSource(
            url=cfg.confluence.url,
            email=cfg.confluence.email,
            api_token=cfg.confluence.api_token,
        )
    if active == "confluence_server":
        return ConfluenceServerSource(
            url=cfg.confluence_server.url,
            bearer_token=cfg.confluence_server.bearer_token,
            root_page_ids=cfg.confluence_server.root_page_ids,
            ssl_verify=cfg.confluence_server.ssl_verify,
            max_depth=cfg.confluence_server.max_depth,
        )
    raise ValueError(f"Unknown source: {active}")
