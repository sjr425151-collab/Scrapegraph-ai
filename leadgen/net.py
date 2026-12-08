"""HTTP, DNS-over-HTTPS and rate-limited search helpers (stdlib + requests)."""

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional
from urllib.parse import urlparse

import requests

from . import config

log = logging.getLogger("leadgen")
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)
_local = threading.local()


def session() -> requests.Session:
    """Return a per-thread requests session."""
    if not hasattr(_local, "s"):
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        _local.s = s
    return _local.s


@dataclass
class Page:
    url: str
    final_url: str
    status: Optional[int]
    error: Optional[str]
    text: str = ""
    elapsed: float = 0.0  # seconds to first response
    server: str = ""  # Server response header (e.g. "cloudflare")


def behind_proxy() -> bool:
    """True when traffic goes through an egress proxy, where a failed
    connection may be the proxy's doing rather than the website's."""
    return bool(os.getenv("HTTPS_PROXY") or os.getenv("https_proxy"))


def fetch(url: str, timeout: int = 12) -> Page:
    """GET a URL, never raising. HTML bodies are truncated to 400 KB.
    Connection-level failures are retried once."""
    error = ""
    for attempt in range(2):
        try:
            r = session().get(url, timeout=timeout, allow_redirects=True)
            ctype = r.headers.get("content-type", "")
            text = r.text[:400_000] if ("html" in ctype or not ctype) else ""
            return Page(
                url,
                r.url,
                r.status_code,
                None,
                text,
                r.elapsed.total_seconds(),
                r.headers.get("server", "").lower(),
            )
        except (
            requests.exceptions.SSLError,
            requests.exceptions.TooManyRedirects,
        ) as e:
            return Page(url, url, None, type(e).__name__)
        except requests.RequestException as e:
            error = type(e).__name__
            if attempt == 0:
                time.sleep(2)
    return Page(url, url, None, error)


@lru_cache(maxsize=8192)
def dns_status(host: str) -> str:
    """Resolve via DNS-over-HTTPS: 'ok', 'nxdomain', 'noaddr' or 'unknown'."""
    for url, headers in (
        ("https://dns.google/resolve", {}),
        ("https://cloudflare-dns.com/dns-query", {"accept": "application/dns-json"}),
    ):
        try:
            j = (
                session()
                .get(
                    url, params={"name": host, "type": "A"}, headers=headers, timeout=10
                )
                .json()
            )
        except (requests.RequestException, ValueError):
            continue
        if j.get("Status") == 3:
            return "nxdomain"
        if j.get("Status") == 0:
            answers = j.get("Answer") or []
            return "ok" if any(a.get("type") in (1, 5) for a in answers) else "noaddr"
    return "unknown"


@lru_cache(maxsize=1)
def plain_http_available() -> bool:
    """Some sandboxes only proxy HTTPS; then http:// failures prove nothing."""
    return fetch("http://example.com", timeout=8).status == 200


_search_lock = threading.Lock()
_last_search = [0.0]
_cache: dict = {}
_cache_path = [""]
missed_queries: list[str] = []


def load_search_cache(path: str) -> None:
    """Search results are cached on disk (saves API spend on re-runs and lets
    results gathered elsewhere be imported)."""
    _cache_path[0] = path
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            _cache.update(json.load(f))


def save_search_cache() -> None:
    if _cache_path[0]:
        with open(_cache_path[0], "w", encoding="utf-8") as f:
            json.dump(_cache, f, indent=1, sort_keys=True)


def search_provider() -> str:
    if os.getenv("SERPER_API_KEY"):
        return "serper"
    if os.getenv("BRAVE_API_KEY"):
        return "brave"
    return ""


def search(query: str, max_results: int = 10) -> Optional[list[dict]]:
    """Web search via an official API (Serper or Brave), cached by query.

    Returns [{url, title, snippet}], or None when no provider is configured
    or the call failed (the caller then treats the check as incomplete).
    """
    key = query.strip().lower()
    if key in _cache:
        return _cache[key][:max_results]
    provider = search_provider()
    if not provider:
        missed_queries.append(query)
        return None
    with _search_lock:
        wait = config.SEARCH_INTERVAL - (time.time() - _last_search[0])
        if wait > 0:
            time.sleep(wait)
        try:
            results = _serper(query) if provider == "serper" else _brave(query)
        except (requests.RequestException, ValueError, KeyError) as e:
            log.warning("search failed (%s): %s", type(e).__name__, query)
            results = None
        _last_search[0] = time.time()
    if results is not None:
        _cache[key] = results
    return None if results is None else results[:max_results]


def _serper(query: str) -> list[dict]:
    r = session().post(
        "https://google.serper.dev/search",
        json={"q": query, "gl": "us", "num": 10},
        headers={"X-API-KEY": os.environ["SERPER_API_KEY"]},
        timeout=20,
    )
    r.raise_for_status()
    j = r.json()
    out = [
        {"url": x["link"], "title": x.get("title", ""), "snippet": x.get("snippet", "")}
        for x in j.get("organic", [])
    ]
    kg = j.get("knowledgeGraph") or {}
    if kg.get("website"):  # Google's own business panel
        out.insert(
            0,
            {
                "url": kg["website"],
                "title": kg.get("title", ""),
                "snippet": " ".join(
                    str(v) for v in (kg.get("attributes") or {}).values()
                ),
            },
        )
    return out


def _brave(query: str) -> list[dict]:
    r = session().get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": 10, "country": "us"},
        headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"]},
        timeout=20,
    )
    r.raise_for_status()
    return [
        {
            "url": x["url"],
            "title": x.get("title", ""),
            "snippet": x.get("description", ""),
        }
        for x in (r.json().get("web") or {}).get("results", [])
    ]


def registrable_domain(url_or_host: str) -> str:
    """Rough eTLD+1 ('www.foo.bar.com' -> 'bar.com'); fine for US .com/.net/.biz."""
    host = urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host
    host = (host or "").lower().rstrip(".")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])
