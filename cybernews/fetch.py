"""Downloading pages without reaching into the user's own network."""

import ipaddress
import json
import re
import socket
import time
import unicodedata
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx

from .urls import is_apple_news, is_link

USER_AGENT = "Mozilla/5.0 (compatible; NewsReader/1.0)"
MAX_BYTES = 50 * 1024 * 1024
MAX_SECONDS = 120
QUIET_SECONDS = 30  # longest wait with nothing arriving
CONNECT_SECONDS = 5
MAX_REDIRECTS = 5
BLOCKED = {401, 403, 429, 451}

Reason = Literal["blocked", "not_found", "too_large", "timeout", "unsafe_address", "unsupported", "network"]


class FetchError(Exception):
    def __init__(self, reason: Reason, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class Fetched:
    url: str
    content_type: str
    body: bytes


def resolve(host: str) -> list[str]:
    return list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))


def fetch(url: str, client: httpx.Client | None = None) -> Fetched:
    if client is None:
        with httpx.Client(timeout=httpx.Timeout(QUIET_SECONDS, connect=CONNECT_SECONDS)) as client:
            return _fetch(url, client)
    return _fetch(url, client)


def _fetch(url: str, client: httpx.Client) -> Fetched:
    deadline = time.monotonic() + MAX_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        result = _get(url, client, deadline)
        if isinstance(result, Fetched):
            if not (original := _original(result)):
                return result
            result = original
        url = urljoin(url, result)
    raise FetchError("network", "The site kept redirecting to another address.")


def original_address(url: str, client: httpx.Client | None = None) -> str:
    """Where an Apple News link leads. The link itself if that is unknown, or if it is any other link."""
    if not is_apple_news(url):
        return url
    if client is None:
        with httpx.Client(timeout=httpx.Timeout(QUIET_SECONDS, connect=CONNECT_SECONDS)) as client:
            return original_address(url, client)
    try:
        page = _get(url, client, time.monotonic() + QUIET_SECONDS)
    except FetchError:
        return url
    return (_original(page) if isinstance(page, Fetched) else None) or url


def _original(page: Fetched) -> str | None:
    """An Apple News page holds no article. It only sends a browser on to the publisher, with a script."""
    if not is_apple_news(page.url):
        return None
    text = page.body.decode("utf-8", errors="replace")
    for found in re.findall(r'redirectToUrlAfterTimeout\(\s*("(?:[^"\\]|\\.)*")', text):
        try:
            address = json.loads(found)
        except ValueError:
            continue
        if is_link(address):
            return address
    return None


def _get(url: str, client: httpx.Client, deadline: float) -> Fetched | str:
    """Return the page, or the address it redirects to."""
    address_line, addresses = _checked_addresses(url)
    host = address_line.raw_host.decode("ascii")
    error: httpx.HTTPError | None = None
    for address in addresses:
        # Connect to the address that was checked, so the name cannot change underneath us.
        pinned = address_line.copy_with(host=address, fragment=None)
        headers = {"User-Agent": USER_AGENT, "Host": address_line.netloc.decode("ascii")}
        try:
            with client.stream(
                "GET", pinned, headers=headers, extensions={"sni_hostname": host}, follow_redirects=False
            ) as response:
                if response.is_redirect and "location" in response.headers:
                    return response.headers["location"]
                _check_status(response.status_code)
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError("too_large", "The file is larger than 50 MB.")
                    if time.monotonic() > deadline:
                        raise FetchError("timeout", "The site took too long to respond.")
                return Fetched(url, response.headers.get("content-type", ""), bytes(body))
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            error = e
        except httpx.TimeoutException as e:
            raise FetchError("timeout", "The site took too long to respond.") from e
        except httpx.HTTPError as e:
            raise FetchError("network", "The page could not be downloaded.") from e
    raise FetchError("network", "Could not connect to the site.") from error


def _checked_addresses(url: str) -> tuple[httpx.URL, list[str]]:
    try:
        if not unicodedata.is_normalized("NFC", url):  # accents typed as separate marks
            split = urlsplit(url)
            url = split._replace(netloc=unicodedata.normalize("NFC", split.netloc)).geturl()
        parts = httpx.URL(url)  # turns a name with accents into the form that the internet uses
        host = parts.raw_host.decode("ascii")
    except (ValueError, httpx.InvalidURL):
        host = None
    if not host or parts.scheme not in ("http", "https"):
        raise FetchError("unsupported", "Only http and https web addresses can be read.")
    try:
        addresses = resolve(host)
    except (OSError, UnicodeError) as e:
        raise FetchError("network", "The site could not be found. Check the address and your connection.") from e
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise FetchError("unsafe_address", "This address is on a private network, so it was not opened.")
    return parts, addresses


def _check_status(status: int) -> None:
    if status in BLOCKED:
        raise FetchError("blocked", "This site does not allow automated reading. You can paste the text instead.")
    if status in (404, 410):
        raise FetchError("not_found", "The page was not found.")
    if status >= 300:
        raise FetchError("network", f"The site returned an error ({status}).")
