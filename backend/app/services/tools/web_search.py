"""
Web Search and Web Scraping Service.
Implements the priority ladder:
  1. Tavily Search API (primary, when TAVILY_API_KEY is configured)
  2. Firecrawl v2 Search API (secondary, when FIRECRAWL_API_KEY is configured)
  3. DuckDuckGo (zero-key resilient fallback)
"""

import asyncio
import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse

import structlog
from backend.app.core.config import settings
from backend.app.services.observability.fallbacks import count_fallback
from backend.app.services.rag.base import mark_requires_scraping
from backend.app.services.tools.content_shape import (
    MIN_USEFUL_CHARS,
    html_to_text,
    salvage_sentences,
    scrape_result_verdict,
)

logger = structlog.get_logger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TAVILY_MAX_TOKENS = 4000
SEARCH_TITLE_LIMIT = 500
SEARCH_URL_LIMIT = 2048
SEARCH_SNIPPET_LIMIT = 2000
SEARCH_CONTENT_LIMIT = 10000


def _bounded_text(value: Any, limit: int) -> str:
    """Return a bounded string from untrusted provider output."""
    return value[:limit] if isinstance(value, str) else ""


# Protected network ranges an SSRF-mitigated fetch must never connect to.
_PRIVATE_NETS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),  # unspecified
    ipaddress.ip_network("::1/128"),  # loopback
    ipaddress.ip_network("fc00::/7"),  # unique local
    ipaddress.ip_network("fe80::/10"),  # link-local
    ipaddress.ip_network("ff00::/8"),  # multicast
]
_SSRF_BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "metadata.google.internal"}


def _is_reserved_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in net for net in _PRIVATE_NETS)


async def _validate_public_url(url: str) -> str:
    """
    SSRF guard: ensures ``url`` is http(s), points at a non-reserved hostname/IP,
    and that the host's first DNS resolution is a globally routable address.
    Returns the sanitized URL or raises ValueError.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs containing embedded credentials are not allowed")
    if parsed.port is not None and parsed.port not in (80, 443):
        raise ValueError("Only standard HTTP/HTTPS ports are allowed")
    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL must include a hostname")

    hostname = host.rstrip(".").lower()
    if hostname in _SSRF_BLOCKED_HOSTS or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise ValueError(f"Host '{hostname}' is not a publicly routable destination")

    # Literal IP fast-path: reject reserved/private/protected ranges outright.
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global or _is_reserved_ip(ip) or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError(f"Host '{hostname}' is a private/reserved address")
        return url

    # Hostname → resolve and check every returned address.
    resolved = await asyncio.to_thread(socket.getaddrinfo, hostname, None)
    if not resolved:
        raise ValueError("Hostname did not resolve to a public address")
    for _family, _socktype, _proto, _canon, sockaddr in resolved:
        try:
            addr = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if not addr.is_global or _is_reserved_ip(addr) or addr.is_loopback or addr.is_link_local or addr.is_reserved:
            raise ValueError(f"Host '{hostname}' resolves to a private/reserved address ({addr})")
    return url


async def _fetch_with_ssrf_guard(
    url: str, *, timeout: float = 10.0, max_bytes: int = 1_500_000
) -> tuple[int, str, bytes]:
    """
    Fetches ``url`` while re-validating every redirect against the SSRF guard.
    Returns (status_code, final_url, body).
    """
    import httpx

    current = await _validate_public_url(url)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        for _ in range(10):  # hard redirect cap
            response = await client.get(current, headers={"User-Agent": "NexusAI/1.0"})
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    return response.status_code, current, response.content
                from urllib.parse import urljoin

                current = await _validate_public_url(urljoin(current, location))
                continue
            if len(response.content) > max_bytes:
                return response.status_code, current, response.content[:max_bytes]
            return response.status_code, current, response.content
    return response.status_code, current, response.content


class WebSearchService:
    """
    Combines Tavily / Firecrawl search APIs with a DuckDuckGo free-search fallback.
    """

    def __init__(
        self,
        tavily_key: str | None = None,
        firecrawl_key: str | None = None,
    ):
        self.tavily_key = tavily_key if tavily_key is not None else settings.TAVILY_API_KEY
        self.firecrawl_key = firecrawl_key if firecrawl_key is not None else settings.FIRECRAWL_API_KEY

    async def search(self, query: str, max_results: int = 5) -> list[dict[str, Any]]:
        """
        Executes a web search using the priority ladder:
        Tavily → Firecrawl → DuckDuckGo.
        """
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Search query must be a non-empty string")
        if len(query) > 2000:
            raise ValueError("Search query exceeds the 2000-character limit")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= 10:
            raise ValueError("max_results must be an integer between 1 and 10")
        query = query.strip()

        # 1. Primary: Tavily Search API (clean agentic results, no boilerplate)
        if self.tavily_key:
            try:
                results = await self._search_tavily(query, max_results)
                if results:
                    logger.info("tavily_search_success", query_length=len(query), count=len(results))
                    return results
            except Exception as exc:
                logger.warning("tavily_search_failed_falling_back", error_type=type(exc).__name__)
                count_fallback("web_search:tavily_to_firecrawl")

        # 2. Secondary: Firecrawl Native Search API
        if self.firecrawl_key and not self.firecrawl_key.startswith("fc_placeholder"):
            try:
                results = await self._search_firecrawl(query, max_results)
                if results:
                    logger.info("firecrawl_search_success", query_length=len(query), count=len(results))
                    return results
            except Exception as exc:
                logger.warning("firecrawl_search_failed_falling_back_to_ddg", error_type=type(exc).__name__)
                count_fallback("web_search:firecrawl_to_ddg")

        # 3. Resilient Fallback: DuckDuckGo free search
        try:
            results = await self._search_duckduckgo(query, max_results)
            if results:
                logger.info("duckduckgo_search_success", query_length=len(query), results_count=len(results))
                return results
        except Exception as exc:
            logger.warning("duckduckgo_search_failed", error_type=type(exc).__name__)
            count_fallback("web_search:ddg_failed")

        return []

    async def _search_tavily(self, query: str, max_results: int) -> list[dict[str, Any]]:
        """Calls the Tavily REST API directly via async HTTP."""
        import httpx

        payload = {
            "api_key": self.tavily_key,
            "query": query,
            "max_results": max_results,
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
            "max_tokens": TAVILY_MAX_TOKENS,
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(TAVILY_SEARCH_URL, json=payload)
            response.raise_for_status()
            data = response.json()

        results: list[dict[str, Any]] = []
        for item in data.get("results", [])[:max_results]:
            raw = _bounded_text(item.get("raw_content"), SEARCH_CONTENT_LIMIT)
            snippet = _bounded_text(item.get("content"), SEARCH_SNIPPET_LIMIT) or raw[:300]
            # Tavily is called with include_raw_content=False, so `content` is
            # almost always empty and the real body is a bounded snippet. Flag
            # it rather than leaving the caller to infer it from the length.
            result = {
                "title": _bounded_text(item.get("title"), SEARCH_TITLE_LIMIT),
                "url": _bounded_text(item.get("url"), SEARCH_URL_LIMIT),
                "snippet": snippet,
                "content": raw,
            }
            mark_requires_scraping(result, "tavily_snippet_only")
            results.append(result)
        return results

    async def _search_firecrawl(self, query: str, max_results: int) -> list[dict[str, Any]]:
        """Calls the Firecrawl v2 search API."""
        from firecrawl import FirecrawlApp

        app = FirecrawlApp(api_key=self.firecrawl_key)
        # Firecrawl SDK is synchronous — never block the event loop.
        search_res = await asyncio.to_thread(app.search, query=query, params={"limit": max_results})
        if not search_res or not isinstance(search_res, dict):
            return []

        results: list[dict[str, Any]] = []
        for item in search_res.get("data", [])[:max_results]:
            markdown = _bounded_text(item.get("markdown"), SEARCH_CONTENT_LIMIT)
            snippet = _bounded_text(item.get("description"), SEARCH_SNIPPET_LIMIT) or markdown[:300]
            results.append(
                mark_requires_scraping(
                    {
                        "title": _bounded_text(item.get("title"), SEARCH_TITLE_LIMIT),
                        "url": _bounded_text(item.get("url"), SEARCH_URL_LIMIT),
                        "snippet": snippet,
                        "content": markdown,
                    },
                    "firecrawl_markdown_may_be_extract",
                )
            )
        return results

    async def _search_duckduckgo(self, query: str, max_results: int, retries: int = 3) -> list[dict[str, Any]]:
        """
        Calls the DuckDuckGo search via the `ddgs` metasearch aggregator.

        DDG bot-fingerprints this network intermittently (empty results / timeouts),
        so we retry with backoff across a few engine backends before giving up.
        """
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException

        ddgs = DDGS()
        for attempt in range(1, retries + 1):
            try:
                raw_results = await asyncio.to_thread(
                    ddgs.text, query, max_results=max_results, backend="auto", safesearch="moderate"
                )
                if not raw_results:
                    logger.warning(
                        "duckduckgo_empty_retrying", query_length=len(query), attempt=attempt, retries=retries
                    )
                    await asyncio.sleep(attempt)
                    continue
                # DuckDuckGo has no body at all: `content` is empty by
                # construction and the snippet is everything there is. This is
                # the clearest case of a result that must be scraped to be read.
                return [
                    mark_requires_scraping(
                        {
                            "title": _bounded_text(r.get("title"), SEARCH_TITLE_LIMIT),
                            "url": _bounded_text(r.get("href"), SEARCH_URL_LIMIT),
                            "snippet": _bounded_text(r.get("body"), SEARCH_SNIPPET_LIMIT),
                            "content": "",
                        },
                        "duckduckgo_snippet_only",
                    )
                    for r in raw_results
                ]
            except DDGSException as exc:
                logger.warning(
                    "duckduckgo_blocked_retrying",
                    query_length=len(query),
                    attempt=attempt,
                    error_type=type(exc).__name__,
                )
                await asyncio.sleep(attempt)
            except Exception as exc:
                logger.warning(
                    "duckduckgo_error_retrying", query_length=len(query), attempt=attempt, error_type=type(exc).__name__
                )
                await asyncio.sleep(attempt)
        return []

    async def scrape_url(self, url: str) -> dict[str, Any]:
        """
        Scrapes a URL and converts HTML into clean, LLM-ready markdown using Firecrawl v2.

        The result is shape-validated before it is returned. A block page, an
        unextracted PDF or a navigation shell used to be returned as
        ``success: True`` and then consumed as evidence, which is worse than an
        outright failure: the model reads "Access Denied" as content about the
        topic. A rejected body is either salvaged or reported as a failure, and
        the caller can retry with a different source.
        """
        if not isinstance(url, str) or not url or len(url) > 2048:
            raise ValueError("URL must be a non-empty string of at most 2048 characters")
        # Validate before handing the URL to Firecrawl as well as the direct
        # HTTP fallback; otherwise the primary provider path bypasses our SSRF guard.
        await _validate_public_url(url)

        if self.firecrawl_key and not self.firecrawl_key.startswith("fc_placeholder"):
            try:
                from firecrawl import FirecrawlApp

                app = FirecrawlApp(api_key=self.firecrawl_key)
                # SDK v1: keyword args, not params dict. Blocking SDK → run off-loop.
                scrape_res = await asyncio.to_thread(app.scrape_url, url, formats=["markdown"])
                if hasattr(scrape_res, "markdown"):
                    markdown_content = scrape_res.markdown or ""
                    metadata = getattr(scrape_res, "metadata", None)
                    if isinstance(metadata, dict):
                        title = metadata.get("title") or url
                    else:
                        # firecrawl >= 4.x returns a pydantic ``DocumentMetadata``
                        # object, not a dict, so ``.get`` raised AttributeError --
                        # which the ``except`` below swallowed. Every scrape then
                        # silently fell back to httpx and the whole provider path
                        # was dead code that looked alive.
                        title = getattr(metadata, "title", None) or url
                else:
                    markdown_content = scrape_res.get("markdown", "")
                    title = scrape_res.get("metadata", {}).get("title", url)
                candidate = {
                    "url": url,
                    "title": title,
                    "content": markdown_content,
                    "success": True,
                }
                verdict = scrape_result_verdict(candidate)
                if verdict.ok:
                    return candidate
                logger.warning(
                    "scrape_rejected_content_shape",
                    reason=verdict.reason,
                    detail=verdict.detail,
                    chars=len(markdown_content or ""),
                )
                # Salvage rather than discard: a body with a binary header but
                # readable paragraphs still carries evidence.
                salvaged = salvage_sentences(markdown_content or "")
                if len(salvaged) >= MIN_USEFUL_CHARS:
                    logger.info("scrape_salvaged_partial_content", reason=verdict.reason)
                    return {**candidate, "content": salvaged, "salvaged": True}
                # Fall through to the httpx path, which sometimes succeeds
                # where the primary provider was challenged.
            except Exception as exc:
                logger.warning("firecrawl_scrape_failed_falling_back_to_httpx", error_type=type(exc).__name__)

        # Fallback to basic httpx + html-to-text if Firecrawl is unavailable.
        # Every hop is SSRF-validated (scheme, host, DNS resolution, redirects).
        #
        # This used to `import html2text`, which is not a declared dependency
        # and is not installed. The ModuleNotFoundError was swallowed by the
        # except below, so without Firecrawl configured *every* scrape
        # returned "Unable to scrape webpage content" -- the whole fallback
        # path was dead code that looked alive. html_to_text replaces it with
        # a stdlib converter; see its docstring for the fidelity trade-off.
        try:
            status_code, final_url, content = await _fetch_with_ssrf_guard(url)
            if status_code == 200:
                text = html_to_text(content.decode("utf-8", errors="replace"))[:15000]
                # Same shape validation as the provider path. A 200 from an
                # interstitial is still a block page, and the body length
                # check alone cannot tell the two apart.
                verdict = scrape_result_verdict(
                    {"url": final_url, "title": final_url, "content": text, "success": True}
                )
                if not verdict.ok:
                    logger.warning(
                        "scrape_rejected_content_shape",
                        reason=verdict.reason,
                        detail=verdict.detail,
                        transport="httpx",
                    )
                    return {
                        "url": url,
                        "title": url,
                        "content": f"Unable to scrape webpage content ({verdict.reason}).",
                        "success": False,
                        "rejection_reason": verdict.reason,
                    }
                return {
                    "url": final_url,
                    "title": final_url,
                    "content": text,
                    "success": True,
                }
            logger.warning("basic_http_scrape_non_200", status_code=status_code)
        except Exception as exc:
            logger.error("basic_http_scrape_failed", error_type=type(exc).__name__)

        return {
            "url": url,
            "title": url,
            "content": "Unable to scrape webpage content.",
            "success": False,
        }


web_search_service = WebSearchService()
