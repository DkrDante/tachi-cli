"""HTTP client. curl_cffi impersonates a real Chrome TLS fingerprint, which gets
past the basic Cloudflare checks that block plain `requests`."""

from __future__ import annotations

import threading

from bs4 import BeautifulSoup
from curl_cffi import requests as creq

from . import __version__

TIMEOUT = 20
_local = threading.local()


class HttpError(Exception):
    pass


API_UA = f"tachi-cli/{__version__} (+https://github.com/keiyoushi/extensions-source)"


def session(api: bool = False) -> creq.Session:
    """Browser-like session for websites; plain, honestly-identified one for APIs
    (MangaDex rejects clients that pose as browsers)."""
    key = "api_session" if api else "session"
    s = getattr(_local, key, None)
    if s is None:
        s = creq.Session(timeout=TIMEOUT, headers={"User-Agent": API_UA}) if api \
            else creq.Session(impersonate="chrome", timeout=TIMEOUT)
        setattr(_local, key, s)
    return s


def request(method: str, url: str, *, headers: dict | None = None, data=None, params=None, ok404=False, api=False):
    try:
        r = session(api).request(method, url, headers=headers, data=data, params=params, allow_redirects=True)
    except Exception as e:  # network / TLS errors
        raise HttpError(f"{method} {url}: {e}") from e
    if r.status_code == 404 and ok404:
        return r
    if r.status_code >= 400:
        hint = " (Cloudflare challenge?)" if r.status_code in (403, 503) and "cloudflare" in r.text[:5000].lower() else ""
        raise HttpError(f"{method} {url}: HTTP {r.status_code}{hint}")
    return r


def get(url: str, **kw):
    return request("GET", url, **kw)


def post(url: str, **kw):
    return request("POST", url, **kw)


def soup(resp) -> BeautifulSoup:
    doc = BeautifulSoup(resp.content, "lxml")
    doc.url = str(resp.url)  # type: ignore[attr-defined]
    return doc


def get_soup(url: str, **kw) -> BeautifulSoup:
    return soup(get(url, **kw))
