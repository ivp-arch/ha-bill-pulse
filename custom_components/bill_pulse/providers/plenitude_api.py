"""HTTP client of the Eni Plenitude customer area (unofficial, undocumented).

The protocol (URLs, form fields, the browser identity the firewall expects and
the portal session handling) follows ha-plenitude by paoloaq
(https://github.com/paoloaq/ha-plenitude, commit 92f3ca7, MIT License, see
NOTICE); the code is our own.

Sign-in chain:
  1. the customer area page (firewall cookies) and the Gigya bootstrap (device
     cookies), once per client;
  2. Gigya ``accounts.login`` with the password -> ``login_token``, a Gigya
     session asked for 30 days;
  3. ``accounts.getJWT`` with the ``login_token`` -> a short-lived JWT;
  4. ``serviceDAp/api/c360/getJwe`` with the JWT -> portal session cookies.
Steps 3-4 open a new portal session without the password while the Gigya
session lives. The portal closes its session after less than an hour of
inactivity; it is reopened once per request.

The cookies live in the client session: it must not be shared with other
integrations (see Provider.OWN_SESSION). Gigya ties the login_token to the
device cookies (gmid, ucid...) the login was made with, so those are kept with
the token and put back into a new session before the first request; the
firewall cookies (TS...) and the portal session cookies are not kept.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import string
from datetime import date
from http.cookies import SimpleCookie
from typing import Any

import aiohttp
from homeassistant.util import dt as dt_util
from yarl import URL

from .base import ProviderAuthError, ProviderError

_LOGGER = logging.getLogger(__name__)

GIGYA_API_KEY = "4_QsDZw2Yu7M9yCRldyBrBhg"  # public key of the site, in the page source
GIGYA_BASE = "https://login.eniplenitude.com"
PORTAL_BASE = "https://eniplenitude.com"
SERVICE_BASE = f"{PORTAL_BASE}/serviceDAp"
PAGE_URL = f"{PORTAL_BASE}/my-eni"
SESSION_EXPIRATION = 30 * 86400  # seconds of Gigya session asked at login

# The firewall only accepts a browser: present a current Firefox (no client
# hints, unlike Chrome). Firefox 160 was current on 2026-11-22 and a major
# version ships about every four weeks: advance one every 30 days.
_FIREFOX_VERSION = 160
_FIREFOX_DATE = date(2026, 11, 22)
_FIREFOX_DAYS_PER_VERSION = 30

# Portal answers meaning "your session is over" (406 after inactivity).
_SESSION_OVER = frozenset({301, 302, 303, 307, 308, 401, 403, 406})
# Gigya login errors that reject the user: credentials, CAPTCHA, locked account.
_REJECTED_FAMILIES = frozenset({401, 403})
_TIMEOUT = aiohttp.ClientTimeout(total=30)
_LOG_HASH_ALPHABET = string.digits + string.ascii_letters
_LONG_NUMBER = re.compile(r"\d{5,}")
_COOKIE_HOST = "eniplenitude.com"
_PORTAL_SESSION_COOKIES = frozenset({"GYSESSION", "G-GENUI"})
_FIREWALL_PREFIX = "TS"
_COOKIE_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+\-.^_`|~]+")


class _PortalSessionOver(ProviderError):
    """The portal no longer accepts the session cookies."""


def user_agent(today: date | None = None) -> str:
    days = max(0, ((today or dt_util.now().date()) - _FIREFOX_DATE).days)
    version = _FIREFOX_VERSION + days // _FIREFOX_DAYS_PER_VERSION
    return f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:{version}.0) Gecko/20100101 Firefox/{version}.0"


def _masked(url: str) -> str:
    """Host and path for logs: no query, customer and account codes masked."""
    parsed = URL(url)
    return f"{parsed.host}{_LONG_NUMBER.sub('…', parsed.path)}"


def _gigya_code(result: dict) -> int:
    try:
        return int(result.get("errorCode", 0))
    except (TypeError, ValueError):
        return -1


def _headers(same_origin: bool, post: bool = False) -> dict[str, str]:
    """Headers of a request made by the customer area page, as Firefox sends them."""
    headers = {
        "User-Agent": user_agent(),
        "Accept": "application/json, text/plain, */*" if same_origin else "*/*",
        "Accept-Language": "it-IT,it;q=0.9",
        # Towards Gigya (another origin) the referrer is reduced to the origin.
        "Referer": f"{PAGE_URL}/home" if same_origin else f"{PORTAL_BASE}/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin" if same_origin else "same-site",
    }
    if post:
        headers["Origin"] = PORTAL_BASE
    return headers


def _page_headers() -> dict[str, str]:
    return {
        "User-Agent": user_agent(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "it-IT,it;q=0.9",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }


def _on_site(domain: str) -> bool:
    host = domain.lstrip(".")
    return host == _COOKIE_HOST or host.endswith(f".{_COOKIE_HOST}")


def _device_cookies(stored: Any) -> list[dict[str, str]]:
    """Valid stored device cookies; anything malformed is dropped (stored data is untrusted)."""
    if not isinstance(stored, list):
        return []
    valid = []
    for item in stored:
        if not isinstance(item, dict):
            continue
        name, value, domain = item.get("name"), item.get("value"), item.get("domain")
        if not all(isinstance(text, str) for text in (name, value, domain)):
            continue
        if _COOKIE_NAME.fullmatch(name) and _on_site(domain):
            valid.append({"name": name, "value": value, "domain": domain})
    return valid


def _log_hash() -> str:
    """Random 22-character trace id, as the web app generates it."""
    return "".join(secrets.choice(_LOG_HASH_ALPHABET) for _ in range(22))


class PlenitudeClient:
    def __init__(
        self, session: aiohttp.ClientSession, login_token: str | None, device_cookies: Any = None
    ) -> None:
        self._session = session
        self.login_token = login_token
        # Gigya cookies of the device that made the login (see the module docstring).
        self.device_cookies = _device_cookies(device_cookies)
        self._warmed_up = False
        self._portal_open = False
        # Counts portal sessions: a request that failed on an old one does not
        # close the session another request has just reopened.
        self._generation = 0
        self._lock = asyncio.Lock()

    # --- transport -------------------------------------------------------------

    async def _send(self, method: str, url: str, **kwargs: Any) -> tuple[int, str, str]:
        """Status, content type and body of one request; transport errors are ProviderError."""
        try:
            async with self._session.request(method, url, timeout=_TIMEOUT, **kwargs) as resp:
                body = await resp.text(errors="replace")
                content_type = resp.headers.get("Content-Type", "")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProviderError(f"request failed: {type(err).__name__}") from err
        _LOGGER.debug("Plenitude: %s %s: HTTP %s", method, _masked(url), resp.status)
        return resp.status, content_type, body

    async def _gigya(self, method: str, data: dict[str, str]) -> dict:
        form = {"APIKey": GIGYA_API_KEY, "sdk": "js_latest", "pageURL": PAGE_URL, "format": "json", **data}
        status, _, body = await self._send(
            "POST", f"{GIGYA_BASE}/{method}", data=form, headers=_headers(same_origin=False, post=True)
        )
        try:
            result = json.loads(body)
        except ValueError:
            result = None
        if status >= 500 or not isinstance(result, dict):
            raise ProviderError(f"{method}: unexpected answer (HTTP {status})")
        return result

    async def _warm_up(self) -> None:
        """Visit the page and the Gigya bootstrap once, as a browser does, for their cookies."""
        if self._warmed_up:
            return
        self._restore_device_cookies()
        status, _, _ = await self._send("GET", PAGE_URL, headers=_page_headers())
        if status >= 400:
            raise ProviderError(f"customer area page: HTTP {status}")
        await self._send(
            "GET",
            f"{GIGYA_BASE}/accounts.webSdkBootstrap",
            params={"apiKey": GIGYA_API_KEY, "pageURL": PAGE_URL, "sdk": "js_latest", "format": "json"},
            headers=_headers(same_origin=False),
        )
        self._warmed_up = True

    def _restore_device_cookies(self) -> None:
        for cookie in self.device_cookies:
            host = cookie["domain"].lstrip(".")
            morsel = SimpleCookie()
            morsel[cookie["name"]] = cookie["value"]
            # A domain cookie: also sent to the subdomains, as Gigya's own are.
            morsel[cookie["name"]]["domain"] = host
            morsel[cookie["name"]]["path"] = "/"
            self._session.cookie_jar.update_cookies(morsel, URL(f"https://{host}/"))

    def _keep_device_cookies(self) -> None:
        """Snapshot the Gigya cookies right after a login (not the firewall or portal ones)."""
        kept = [
            {"name": cookie.key, "value": cookie.value, "domain": cookie["domain"]}
            for cookie in self._session.cookie_jar
            if _on_site(cookie["domain"] or "")
            and not cookie.key.startswith(_FIREWALL_PREFIX)
            and cookie.key not in _PORTAL_SESSION_COOKIES
        ]
        self.device_cookies = _device_cookies(sorted(kept, key=lambda c: (c["name"], c["domain"])))
        _LOGGER.debug("Plenitude: %d device cookies kept with the session", len(self.device_cookies))

    # --- sessions ----------------------------------------------------------------

    async def async_login(self, email: str, password: str) -> str:
        """Sign in with the password; return the new login_token (the portal is opened too)."""
        async with self._lock:
            await self._warm_up()
            result = await self._gigya(
                "accounts.login",
                {
                    "loginID": email,
                    "password": password,
                    "sessionExpiration": str(SESSION_EXPIRATION),
                    "targetEnv": "jssdk",
                    "include": "profile,data,id_token,",
                    "includeUserInfo": "true",
                    "loginMode": "standard",
                    "authMode": "cookie",
                    "lang": "it",
                    "source": "showScreenSet",
                },
            )
            if code := _gigya_code(result):
                if code // 1000 in _REJECTED_FAMILIES:
                    _LOGGER.warning("Plenitude: sign-in rejected (Gigya %s), reauthentication needed", code)
                    raise ProviderAuthError(f"login rejected (Gigya {code})")
                _LOGGER.debug("Plenitude: sign-in failed (Gigya %s)", code)
                raise ProviderError(f"login failed (Gigya {code})")
            token = (result.get("sessionInfo") or {}).get("login_token")
            if not isinstance(token, str) or not token:
                raise ProviderError("login answer without login_token")
            self.login_token = token
            self._keep_device_cookies()
            self._portal_open = False
            await self._open_portal()
            return token

    async def _open_portal(self) -> None:
        """Open a portal session from the Gigya session (no password). Call with the lock held."""
        if not self.login_token:
            _LOGGER.warning("Plenitude: no session or password stored, sign in again")
            raise ProviderAuthError("no login token")
        await self._warm_up()
        result = await self._gigya("accounts.getJWT", {"login_token": self.login_token, "authMode": "cookie"})
        if code := _gigya_code(result):
            # Broader than at login (401xxx/403xxx): any 4xxxxx here, e.g. 400xxx for an
            # expired or malformed login_token, means the stored session is unusable.
            if code // 100000 == 4:
                # 4xxxxx: the Gigya session is over, invalid or revoked: only the password helps.
                _LOGGER.warning("Plenitude: session refused (Gigya %s), reauthentication needed", code)
                raise ProviderAuthError(f"session refused (Gigya {code})")
            # 5xxxxx (server faults) or an unreadable code: try again at the next update.
            _LOGGER.debug("Plenitude: session check failed (Gigya %s)", code)
            raise ProviderError(f"session check failed (Gigya {code})")
        jwt = result.get("id_token")
        if not isinstance(jwt, str) or not jwt:
            raise ProviderError("getJWT answer without id_token")
        headers = {**_headers(same_origin=True), "JWT": jwt, "Referer": PAGE_URL}
        status, _, _ = await self._send(
            "GET",
            f"{SERVICE_BASE}/api/c360/getJwe",
            params={"channel": "PORTAL", "logHash": _log_hash()},
            headers=headers,
            allow_redirects=False,
        )
        # Even a 401/403 is transient here: the JWT was just issued, the password would not help.
        if not 200 <= status < 300:
            raise ProviderError(f"getJwe: HTTP {status}")
        self._portal_open = True
        self._generation += 1

    async def _service(self, method: str, path: str, body: dict | None) -> Any:
        url = f"{SERVICE_BASE}{path}"
        status, content_type, text = await self._send(
            method,
            url,
            params={"logHash": _log_hash(), "channel": "PORTAL"},
            json=body,
            headers=_headers(same_origin=True, post=method != "GET"),
            allow_redirects=False,
        )
        if status in _SESSION_OVER:
            raise _PortalSessionOver(f"HTTP {status}")
        if status == 204:
            return None
        if status >= 300:
            raise ProviderError(f"{_masked(url)}: HTTP {status}")
        if "json" not in content_type:
            # The portal answers its login page when the session is gone.
            raise _PortalSessionOver("not JSON")
        if not text.strip():
            # A JSON answer with no body: the bill list does this before the first bill.
            return None
        try:
            return json.loads(text)
        except ValueError as err:
            raise ProviderError(f"{_masked(url)}: invalid JSON") from err

    async def async_request(self, method: str, path: str, body: dict | None = None) -> Any:
        """Call a portal service; reopen an expired portal session once and repeat."""
        for attempt in (1, 2):
            async with self._lock:
                if not self._portal_open:
                    await self._open_portal()
                generation = self._generation
            try:
                return await self._service(method, path, body)
            except _PortalSessionOver as err:
                async with self._lock:
                    if self._generation == generation:
                        self._portal_open = False
                if attempt == 2:
                    raise ProviderError(f"portal session refused after reopening ({err})") from err
                _LOGGER.debug("Plenitude: portal session over (%s), reopening once", err)
        raise AssertionError("unreachable")
