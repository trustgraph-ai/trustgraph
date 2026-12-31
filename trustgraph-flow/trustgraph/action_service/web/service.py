"""
Web Remote Action Service - DuckDuckGo search and web content fetching.

Provides two operations via the 'operation' input:
  - search: Search DuckDuckGo and return formatted results.
  - fetch: Fetch and parse content from a webpage URL.

Inputs:
    operation: TextBlobArtifact with "search" or "fetch".
    query: TextBlobArtifact with search query (for search).
    url: TextBlobArtifact with URL to fetch (for fetch).
    max-results: TextBlobArtifact with max results (optional).

Outputs:
    output: TextBlobArtifact with search results or page content.

Example remote-action config (two capabilities, same queue):
{
    "web-search": "{
        \"request-topic\": \"request:tg:web\",
        \"response-topic\": \"response:tg:web\"
    }",
    "web-fetch": "{
        \"request-topic\": \"request:tg:web\",
        \"response-topic\": \"response:tg:web\"
    }"
}
"""

import ipaddress
import math
import re
import logging
import socket
import time
import urllib.parse
from datetime import datetime, timedelta

import httpx
from bs4 import BeautifulSoup

from ... base import RemoteActionService

logger = logging.getLogger(__name__)

default_ident = "web-action-service"
default_topic = "web"
default_http_timeout = 30.0

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/91.0.4472.124 Safari/537.36"
)


class RateLimiter:

    def __init__(self, requests_per_minute=30):
        self.requests_per_minute = requests_per_minute
        self.requests = []

    async def acquire(self):
        import asyncio
        now = datetime.now()
        self.requests = [
            req for req in self.requests
            if now - req < timedelta(minutes=1)
        ]
        if len(self.requests) >= self.requests_per_minute:
            wait_time = 60 - (now - self.requests[0]).total_seconds()
            if wait_time > 0:
                await asyncio.sleep(wait_time)
        self.requests.append(now)


class Processor(RemoteActionService):

    inputs = {
        "operation": {"artifact-type": "TextBlobArtifact"},
        "query": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "url": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
        "max-results": {
            "artifact-type": "TextBlobArtifact", "optional": True,
        },
    }
    outputs = {
        "output": {"artifact-type": "TextBlobArtifact"},
    }

    def __init__(self, **params):
        http_timeout = params.get("http_timeout", default_http_timeout)
        if (
            isinstance(http_timeout, bool)
            or not isinstance(http_timeout, (int, float))
            or not math.isfinite(http_timeout)
            or http_timeout <= 0
        ):
            raise ValueError(
                "http_timeout must be a positive number, "
                f"got {http_timeout!r}"
            )
        self.http_timeout = float(http_timeout)
        super(Processor, self).__init__(**params)
        self.search_limiter = RateLimiter(requests_per_minute=30)
        self.fetch_limiter = RateLimiter(requests_per_minute=20)
        logger.info("Web action service initialized")

    async def process(self, invocation, inputs):

        if "operation" not in inputs:
            raise ValueError(
                "Missing required input: operation"
            )

        operation = inputs["operation"][0].get("text", "")

        t0 = time.monotonic()

        if operation == "search":
            result = await self._search(inputs)
        elif operation == "fetch":
            result = await self._fetch(inputs)
        else:
            raise ValueError(
                f"Unknown operation: '{operation}'. "
                f"Expected 'search' or 'fetch'."
            )

        duration_ms = int((time.monotonic() - t0) * 1000)

        cap = invocation.explain_text_limit

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}"
               f":{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/web-action",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/WebAction",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": f"Web {operation.title()}"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/operation": [
                {"@value": operation},
            ],
        }

        if operation == "search" and "query" in inputs:
            query = inputs["query"][0].get("text", "")
            node["https://trustgraph.ai/ns/query"] = [
                {"@value": query[:cap] if query else ""},
            ]
        elif operation == "fetch" and "url" in inputs:
            url = inputs["url"][0].get("text", "")
            node["https://trustgraph.ai/ns/url"] = [
                {"@value": url[:cap] if url else ""},
            ]

        output_text = result.get("output", {}).get("text", "")
        node["https://trustgraph.ai/ns/outputLength"] = [
            {"@value": str(len(output_text))},
        ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send_explain({"graph": [node]})

        return result

    async def _search(self, inputs):

        if "query" not in inputs:
            raise ValueError("Missing required input: query")

        query = inputs["query"][0].get("text", "")
        if not query:
            raise ValueError("Missing required input: query")

        max_results = 10
        if "max-results" in inputs:
            max_results = int(
                inputs["max-results"][0].get("text", "10")
            )

        await self.search_limiter.acquire()

        logger.info(f"Searching DuckDuckGo for: {query}")

        data = {"q": query, "b": "", "kl": ""}

        async with httpx.AsyncClient() as client:
            response = await client.post(
                "https://html.duckduckgo.com/html",
                data=data,
                headers={"User-Agent": USER_AGENT},
                timeout=self.http_timeout,
            )
            response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        if not soup:
            return {"output": {"text": "Failed to parse search results."}}

        results = []
        for result in soup.select(".result"):
            title_elem = result.select_one(".result__title")
            if not title_elem:
                continue

            link_elem = title_elem.find("a")
            if not link_elem:
                continue

            title = link_elem.get_text(strip=True)
            link = link_elem.get("href", "")

            if "y.js" in link:
                continue

            if link.startswith("//duckduckgo.com/l/?uddg="):
                link = urllib.parse.unquote(
                    link.split("uddg=")[1].split("&")[0]
                )

            snippet_elem = result.select_one(".result__snippet")
            snippet = (
                snippet_elem.get_text(strip=True) if snippet_elem
                else ""
            )

            results.append({
                "position": len(results) + 1,
                "title": title,
                "link": link,
                "snippet": snippet,
            })

            if len(results) >= max_results:
                break

        if not results:
            text = (
                "No results were found for your search query. "
                "This could be due to DuckDuckGo's bot detection "
                "or the query returned no matches."
            )
        else:
            lines = [f"Found {len(results)} search results:\n"]
            for r in results:
                lines.append(f"{r['position']}. {r['title']}")
                lines.append(f"   URL: {r['link']}")
                lines.append(f"   Summary: {r['snippet']}")
                lines.append("")
            text = "\n".join(lines)

        logger.info(f"Search returned {len(results)} results")

        return {"output": {"text": text}}

    @staticmethod
    def _validate_fetch_url(url):
        # Action services making outbound HTTP requests on caller-supplied
        # URLs are an SSRF attack surface: a crafted URL can target internal
        # services, cloud metadata endpoints (169.254.169.254), or loopback
        # addresses. Redirects can bypass URL-only checks, so they are
        # disabled entirely.
        #
        # Residual risk: DNS rebinding — a hostname could resolve to a public
        # IP here but to a private IP when the HTTP client connects moments
        # later. Mitigating this requires a custom transport that pins the
        # resolved IP through to the connection. Deferred until this service
        # is in active production use.

        parsed = urllib.parse.urlparse(url)

        if parsed.scheme not in ("http", "https"):
            raise ValueError(
                f"Only http and https schemes are allowed, "
                f"got '{parsed.scheme}'"
            )

        hostname = parsed.hostname
        if not hostname:
            raise ValueError("URL has no hostname")

        try:
            addrinfos = socket.getaddrinfo(hostname, None)
        except socket.gaierror as e:
            raise ValueError(
                f"Could not resolve hostname '{hostname}': {e}"
            )

        for _family, _type, _proto, _canonname, sockaddr in addrinfos:
            ip = ipaddress.ip_address(sockaddr[0])
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
            ):
                raise ValueError(
                    "URL resolves to a non-public IP address. "
                    "Requests to private, loopback, link-local, and "
                    "reserved addresses are blocked."
                )
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                mapped = ip.ipv4_mapped
                if (
                    mapped.is_private
                    or mapped.is_loopback
                    or mapped.is_link_local
                    or mapped.is_reserved
                    or mapped.is_multicast
                ):
                    raise ValueError(
                        "URL resolves to a non-public IP address. "
                        "Requests to private, loopback, link-local, and "
                        "reserved addresses are blocked."
                    )

    async def _fetch(self, inputs):

        if "url" not in inputs:
            raise ValueError("Missing required input: url")

        url = inputs["url"][0].get("text", "")
        if not url:
            raise ValueError("Missing required input: url")

        self._validate_fetch_url(url)

        await self.fetch_limiter.acquire()

        logger.info(f"Fetching content from: {url}")

        async with httpx.AsyncClient() as client:
            response = await client.get(
                url,
                headers={"User-Agent": USER_AGENT},
                follow_redirects=False,
                timeout=self.http_timeout,
            )
            response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        for element in soup(
            ["script", "style", "nav", "header", "footer"]
        ):
            element.decompose()

        text = soup.get_text()

        lines = (line.strip() for line in text.splitlines())
        chunks = (
            phrase.strip()
            for line in lines
            for phrase in line.split("  ")
        )
        text = " ".join(chunk for chunk in chunks if chunk)
        text = re.sub(r"\s+", " ", text).strip()

        if len(text) > 8000:
            text = text[:8000] + "... [content truncated]"

        logger.info(f"Fetched {len(text)} characters from {url}")

        return {"output": {"text": text}}

    @staticmethod
    def add_args(parser):
        RemoteActionService.add_args(parser)
        for action in parser._actions:
            if '--topic' in action.option_strings:
                action.default = default_topic
                break
        parser.add_argument(
            '--http-timeout',
            type=float,
            default=default_http_timeout,
            help=(
                'HTTP request timeout in seconds for web search and fetch '
                f'(default: {default_http_timeout})'
            ),
        )


def run():
    Processor.launch(default_ident, __doc__)
