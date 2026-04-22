"""
Confluence Server / Data Center REST API v1 client.

Adapted verbatim from the internal data-fetch integration; kept as a private
helper so our async `ConfluenceServerSource` can wrap its sync calls with
`asyncio.to_thread`. Do not import this directly from outside the sources
package — use `ConfluenceServerSource` instead.

Authentication: Bearer token (Personal Access Token) — the recommended
method for Confluence Server/Data Center 7.9+.
"""

import logging
import time
from typing import Optional

import requests

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30  # seconds per request
_PAGE_LIMIT = 50       # max children returned per paginated call
_RATE_DELAY = 0.5      # seconds between paginated calls

# Retry / backoff settings
_MAX_RETRIES = 4       # total attempts (1 original + 3 retries)
_BACKOFF_BASE = 2.0    # seconds; delay = _BACKOFF_BASE ** attempt
_RETRYABLE_CODES = {429, 500, 502, 503, 504}


class ConfluenceServerAPIError(Exception):
    """Raised when the Confluence Server API returns a non-2xx response."""


class ConfluenceServerClient:
    """Thin wrapper around the Confluence Server/DC REST API v1."""

    def __init__(self, base_url: str, bearer_token: str, ssl_verify=True):
        """
        Parameters
        ----------
        bearer_token: Personal Access Token from your Confluence profile
        ssl_verify:   True | False | '/path/to/ca-bundle.crt'
        """
        self.base_url = base_url.rstrip("/")
        self._ssl_verify = ssl_verify
        self._session = requests.Session()
        self._session.headers.update({
            "Accept": "application/json",
            "Authorization": f"Bearer {bearer_token}",
        })

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        url = f"{self.base_url}/rest/api{path}"
        last_exc: Exception = RuntimeError("No attempts made")

        for attempt in range(_MAX_RETRIES):
            try:
                response = self._session.get(
                    url, params=params, timeout=_DEFAULT_TIMEOUT, verify=self._ssl_verify
                )
                if response.status_code in _RETRYABLE_CODES:
                    server_hint = float(response.headers.get("Retry-After", 0))
                    retry_after = max(server_hint, _BACKOFF_BASE ** attempt)
                    logger.warning(
                        "HTTP %s from %s — retrying in %.1fs (attempt %d/%d)",
                        response.status_code, url, retry_after, attempt + 1, _MAX_RETRIES,
                    )
                    time.sleep(retry_after)
                    last_exc = requests.HTTPError(response=response)
                    continue
                response.raise_for_status()
                return response.json()

            except requests.HTTPError as exc:
                raise ConfluenceServerAPIError(
                    f"HTTP {exc.response.status_code} for {url}: {exc.response.text[:200]}"
                ) from exc
            except requests.ConnectionError as exc:
                delay = _BACKOFF_BASE ** attempt
                logger.warning(
                    "Connection error for %s — retrying in %.1fs (attempt %d/%d): %s",
                    url, delay, attempt + 1, _MAX_RETRIES, exc,
                )
                time.sleep(delay)
                last_exc = exc
            except requests.RequestException as exc:
                raise ConfluenceServerAPIError(f"Request failed for {url}: {exc}") from exc

        raise ConfluenceServerAPIError(
            f"All {_MAX_RETRIES} attempts failed for {url}"
        ) from last_exc

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_page(self, page_id: str) -> dict:
        """Return full page metadata including body, labels, history, and ancestors."""
        return self._get(
            f"/content/{page_id}",
            params={
                "expand": (
                    "body.storage,version,space,ancestors,"
                    "history,metadata.labels"
                )
            },
        )

    def get_children_page(
        self, page_id: str, start: int = 0, limit: int = _PAGE_LIMIT
    ) -> dict:
        """Return one page of child-page results (not yet recursive)."""
        return self._get(
            f"/content/{page_id}/child/page",
            params={"start": start, "limit": limit, "expand": "version"},
        )

    def get_all_children(self, page_id: str) -> list:
        """Return *all* child pages, handling Confluence's pagination."""
        children: list = []
        start = 0
        while True:
            data = self.get_children_page(page_id, start=start)
            results = data.get("results", [])
            children.extend(results)
            if len(results) < _PAGE_LIMIT:
                break
            start += _PAGE_LIMIT
            time.sleep(_RATE_DELAY)
        return children
