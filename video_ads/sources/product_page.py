"""Reads product title and description from a public web page."""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
import requests


MAX_PAGE_BYTES = 2 * 1024 * 1024

MAX_REDIRECTS = 5

_BLOCK_PAGE = re.compile(r"just a moment|access denied|attention required|are you a (robot|human)|captcha|"
                         r"403 forbidden|404 not found|page not found|request blocked", re.I)


# Product page scraping
def validate_public_url(url: str) -> str:
    """Accept only http(s) URLs that resolve to public addresses (the app fetches them server-side)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL invalid: foloseste un link complet care incepe cu http:// sau https://")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise ValueError(f"Host necunoscut: {parsed.hostname}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise ValueError("URL-ul indica o adresa interna/privata; este blocat din motive de securitate.")
    return parsed.geturl()


def _meta(soup, *, prop=None, name=None) -> str:
    tag = soup.find("meta", attrs={"property": prop}) if prop else soup.find("meta", attrs={"name": name})
    content = tag.get("content") if tag else None
    return content.strip() if isinstance(content, str) else ""


def _fetch_page(url: str) -> tuple[bytes, str]:
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        validate_public_url(current)
        r = requests.get(current, timeout=20, headers={"User-Agent": "Mozilla/5.0"},
                         allow_redirects=False, stream=True)
        try:
            if r.is_redirect and r.headers.get("location"):
                current = urljoin(current, r.headers["location"])
                continue
            r.raise_for_status()
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    break
            return body[:MAX_PAGE_BYTES], current
        finally:
            r.close()
    raise ValueError("Prea multe redirectari.")


def fetch_product(url):
    body, final_url = _fetch_page(url)
    # Parse the raw bytes: `r.text` guesses ISO-8859-1 when the server sends no charset, which garbles
    # Romanian diacritics. BeautifulSoup detects the real encoding from <meta charset>/BOM.
    soup = BeautifulSoup(body, "html.parser")
    title = (_meta(soup, prop="og:title") or _meta(soup, name="twitter:title")
             or (soup.title.string.strip() if soup.title and soup.title.string else "")
             or (soup.h1.get_text(" ", strip=True) if soup.h1 else ""))
    if _BLOCK_PAGE.search(title):
        raise ValueError(f"Pagina pare protejata sau indisponibila (titlu: «{title.strip()}»).")
    desc = (_meta(soup, prop="og:description") or _meta(soup, name="description")
            or _meta(soup, name="twitter:description"))
    return {"url": url, "title": title.strip(), "description": desc.strip()[:1500]}
