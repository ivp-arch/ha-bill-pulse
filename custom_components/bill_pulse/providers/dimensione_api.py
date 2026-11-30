"""HTTP client of the Dimensione customer area (unofficial, undocumented).

The portal is a Laravel + Inertia.js app. Pages answer an Inertia JSON object
``{component, props, url, version}`` to requests carrying ``X-Inertia: true``
and the current ``X-Inertia-Version``; a stale version gets 409 with
``X-Inertia-Location``, where a full (HTML) visit gives the new version in the
``data-page`` attribute.

Login (shapes seen by a real-login probe on 2026-11-29):
  1. ``GET /login`` (HTML): ``data-page`` with the version, cookies
     ``XSRF-TOKEN`` and ``dimensione_area_clienti_session``;
  2. ``POST /login`` ``{email, password, remember}`` -> 302 ``/otp``;
  3. ``GET /otp`` -> ``auth/VerifyOtp`` with ``props.session_token``;
  4. ``POST /otp`` ``{session_token, otp_code}`` -> 302 ``/dashboard``. A wrong
     code -> 302 ``/`` and ``props.errors.otp_code`` on the next ``GET /otp``;
     the token is then dead (the right code sent after it did not log in).

There is no "remember me" cookie: the session is the two cookies, renewed by
every answer for 2 hours of inactivity. They are kept once, right after the
login; no password is kept, so a refused session is a ProviderAuthError and
never a silent new login.

The cookies live in the client session: it must not be shared with other
integrations (see Provider.OWN_SESSION). Responses carry personal data
(customer, tax codes, router and PPPoE passwords, IBAN...): bodies are never
logged nor put in exception messages, and cookie values are never logged.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import Any, NoReturn
from urllib.parse import unquote

import aiohttp
from yarl import URL

from .base import OtpExpired, OtpRejected, ProviderAuthError, ProviderError
# A browser identity kept current by date; shared with the other portal client.
from .plenitude_api import user_agent

_LOGGER = logging.getLogger(__name__)

HOST = "area-clienti.dimensione.com"
BASE = f"https://{HOST}"
SESSION_COOKIE = "dimensione_area_clienti_session"
XSRF_COOKIE = "XSRF-TOKEN"
_KEPT_COOKIES = (SESSION_COOKIE, XSRF_COOKIE)

_REDIRECTS = frozenset({301, 302, 303, 307, 308})
# Answers meaning "your session is over": 401, and 419 (Laravel "page expired", CSRF/session).
_SESSION_OVER = frozenset({401, 419})
_LOGIN_PATHS = frozenset({"/login", "/otp"})
_LOGIN_COMPONENTS = frozenset({"auth/Login", "auth/VerifyOtp"})
_TIMEOUT = aiohttp.ClientTimeout(total=30)
_DATA_PAGE = re.compile(r'\sdata-page="([^"]*)"')
# RFC 7230 token characters: what Laravel's URL-encoded cookie values are made of.
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9!#$%&'*+\-.^_`|~]+")


def _data_page(text: str) -> dict | None:
    """The Inertia page in the data-page attribute of a full (HTML) visit, if any."""
    match = _DATA_PAGE.search(text)
    try:
        page = json.loads(html.unescape(match.group(1))) if match else None
    except ValueError:
        return None
    return page if isinstance(page, dict) else None


def _stored(cookies: Any) -> list[dict[str, str]]:
    """Valid stored cookies, only the two kept ones (stored data is untrusted)."""
    if not isinstance(cookies, list):
        return []
    found: dict[str, str] = {}
    for item in cookies:
        if not isinstance(item, dict):
            continue
        name, value = item.get("name"), item.get("value")
        if name in _KEPT_COOKIES and isinstance(value, str) and _COOKIE_VALUE.fullmatch(value):
            found.setdefault(name, value)
    return [{"name": name, "value": found[name]} for name in _KEPT_COOKIES if name in found]


class _Response:
    __slots__ = ("status", "location", "inertia_location", "json", "text")

    def __init__(self, status: int, headers: Any, text: str) -> None:
        self.status = status
        self.location = headers.get("Location")
        self.inertia_location = headers.get("X-Inertia-Location")
        self.json = "json" in headers.get("Content-Type", "")
        self.text = text

    @property
    def redirect(self) -> bool:
        return self.status in _REDIRECTS


def _path(location: str | None) -> str | None:
    """Path of a portal URL (absolute or relative); None for another host or nothing."""
    if not location:
        return None
    try:
        url = URL(location)
    except ValueError:
        return None
    if url.host is not None and url.host != HOST:
        return None
    return url.path or "/"


class DimensioneClient:
    def __init__(self, session: aiohttp.ClientSession, cookies: Any = None) -> None:
        self._session = session
        self._cookies = _stored(cookies)
        self._version: str | None = None
        # The code step in progress: set by start_login, consumed by complete_login.
        self._session_token: str | None = None
        # One version refresh at a time: concurrent pages share the new version.
        self._version_lock = asyncio.Lock()
        for cookie in self._cookies:
            self._session.cookie_jar.update_cookies({cookie["name"]: cookie["value"]}, URL(f"{BASE}/"))
        if self._cookies:
            _LOGGER.debug("Dimensione: %d session cookies restored", len(self._cookies))

    def stored_cookies(self) -> list[dict[str, str]]:
        """The session cookies to keep: those of the last successful login (or the restored ones)."""
        return [dict(cookie) for cookie in self._cookies]

    # --- transport -------------------------------------------------------------

    def _xsrf(self) -> str | None:
        morsel = self._session.cookie_jar.filter_cookies(URL(f"{BASE}/")).get(XSRF_COOKIE)
        return unquote(morsel.value) if morsel is not None else None

    def _headers(self, inertia: bool, referer: str | None) -> dict[str, str]:
        if not inertia:
            return {
                "User-Agent": user_agent(),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "it-IT,it;q=0.9",
            }
        headers = {
            "User-Agent": user_agent(),
            "Accept": "text/html, application/xhtml+xml",
            "Accept-Language": "it-IT,it;q=0.9",
            # Laravel's back() sends a failed form to the Referer: the page it was submitted from.
            "Referer": f"{BASE}{referer}",
            "X-Inertia": "true",
            "X-Requested-With": "XMLHttpRequest",
        }
        if self._version:
            headers["X-Inertia-Version"] = self._version
        if xsrf := self._xsrf():
            headers["X-XSRF-TOKEN"] = xsrf
        return headers

    async def _send(
        self, method: str, path: str, inertia: bool = True, body: dict | None = None, referer: str | None = None
    ) -> _Response:
        """One request, redirects not followed; transport errors are ProviderError.

        ``referer`` is the portal page the request is made from (default: ``path``).
        """
        headers = self._headers(inertia, referer or path)
        kwargs: dict[str, Any] = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Origin"] = BASE
            kwargs["json"] = body
        try:
            async with self._session.request(
                method, f"{BASE}{path}", headers=headers, timeout=_TIMEOUT, allow_redirects=False, **kwargs
            ) as resp:
                text = await resp.text(errors="replace")
                response = _Response(resp.status, resp.headers, text)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProviderError(f"request failed: {type(err).__name__}") from err
        _LOGGER.debug("Dimensione: %s %s: HTTP %s", method, path, response.status)
        return response

    def _inertia_page(self, response: _Response, path: str) -> dict:
        """The Inertia page object of a 200 JSON answer; the version is updated from it."""
        try:
            page = json.loads(response.text)
        except ValueError as err:
            raise ProviderError(f"{path}: invalid JSON") from err
        if not isinstance(page, dict) or not isinstance(page.get("component"), str):
            raise ProviderError(f"{path}: not an Inertia page")
        if not isinstance(page.get("props"), dict):
            raise ProviderError(f"{path}: page without props")
        if isinstance(page.get("version"), str) and page["version"]:
            self._version = page["version"]
        return page

    def _read_version(self, response: _Response, path: str) -> None:
        """Take the version from the data-page attribute of a full (HTML) visit."""
        page = _data_page(response.text)
        version = page.get("version") if isinstance(page, dict) else None
        if not isinstance(version, str) or not version:
            raise ProviderError(f"{path}: page without Inertia version")
        self._version = version

    # --- login -------------------------------------------------------------------

    async def start_login(self, email: str, password: str) -> None:
        """Sign in with the password up to the code step; rejected credentials -> ProviderAuthError."""
        self._session_token = None
        self._cookies = []
        # A fresh portal session: with live cookies GET /login would redirect instead.
        self._session.cookie_jar.clear_domain(HOST)
        response = await self._send("GET", "/login", inertia=False)
        if response.status != 200:
            raise ProviderError(f"login page: HTTP {response.status}")
        self._read_version(response, "/login")

        response = await self._send(
            "POST", "/login", body={"email": email, "password": password, "remember": True}
        )
        if not response.redirect:
            raise ProviderError(f"login: HTTP {response.status}")
        if _path(response.location) != "/otp":
            # Laravel sends a failed form back (302 to the Referer, or "/") and flashes the
            # errors for the next page: read them on /login, wherever the redirect points.
            # Unverified on the real portal: the probe only saw a successful login.
            errors = await self._errors("/login")
            if errors:
                _LOGGER.warning("Dimensione: sign-in rejected (%s), reauthentication needed", ", ".join(errors))
                raise ProviderAuthError("login rejected")
            raise ProviderError("login did not reach the code step")

        response = await self._send("GET", "/otp", referer="/login")
        if response.status != 200 or not response.json:
            raise ProviderError(f"code page: HTTP {response.status}")
        page = self._inertia_page(response, "/otp")
        token = page["props"].get("session_token")
        if page["component"] != "auth/VerifyOtp" or not isinstance(token, str) or not token:
            raise ProviderError("code page without session token")
        self._session_token = token

    async def _errors(self, path: str) -> list[str]:
        """Names of the fields with errors on the page a failed form was sent back to."""
        response = await self._send("GET", path)
        if response.status != 200 or not response.json:
            return []
        errors = self._inertia_page(response, path)["props"].get("errors")
        return sorted(str(key) for key in errors) if isinstance(errors, dict) else []

    async def complete_login(self, code: str) -> None:
        """Send the one-time code; keep the session cookies on success.

        A wrong code -> OtpRejected; the portal's session_token is then dead, so
        another try needs start_login first. Calling this without a code step in
        progress (never started, or already used) -> ProviderError, nothing sent.
        """
        token, self._session_token = self._session_token, None
        if token is None:
            raise ProviderError("no code step in progress, start the login first")
        response = await self._send("POST", "/otp", body={"session_token": token, "otp_code": code})
        if response.status == 419:
            # "Page expired": the login session behind the code step is gone.
            raise OtpExpired("code step expired")
        if not response.redirect:
            raise ProviderError(f"code: HTTP {response.status}")
        target = _path(response.location)
        if target == "/login":
            # Assumed shape of an expired code or login session (unverified: the
            # probe only tried a wrong code and the right one).
            raise OtpExpired("code step expired")
        if target != "/dashboard":
            # Observed for a wrong code: 302 back (to "/" in the probe, to the Referer /otp
            # here) then props.errors.otp_code on /otp.
            response = await self._send("GET", "/otp")
            if response.redirect and _path(response.location) == "/login":
                raise OtpExpired("code step expired")
            if response.status != 200 or not response.json:
                raise ProviderError(f"code page: HTTP {response.status}")
            errors = self._inertia_page(response, "/otp")["props"].get("errors")
            if isinstance(errors, dict) and "otp_code" in errors:
                raise OtpRejected("code rejected")
            # Errors on other fields, or none, while still at the code step:
            # assumed to be an expired code (unverified).
            raise OtpExpired("code not accepted")
        jar = self._session.cookie_jar.filter_cookies(URL(f"{BASE}/"))
        cookies = _stored([{"name": name, "value": jar[name].value} for name in _KEPT_COOKIES if name in jar])
        if len(cookies) != len(_KEPT_COOKIES):
            raise ProviderError("login without session cookies")
        self._cookies = cookies
        _LOGGER.debug("Dimensione: signed in, %d session cookies kept", len(cookies))

    # --- pages -------------------------------------------------------------------

    async def page(self, path: str) -> dict:
        """The props of an Inertia page; a refused session -> ProviderAuthError (never a new login)."""
        sent_version = self._version
        response = await self._send("GET", path)
        if response.status == 409 and response.inertia_location:
            async with self._version_lock:
                # Another page may have read the new version meanwhile.
                if self._version == sent_version:
                    await self._refresh_version(response.inertia_location)
            response = await self._send("GET", path)
            if response.status == 409:
                raise ProviderError(f"{path}: Inertia version still refused")
        if response.status == 200 and response.json:
            return self._inertia_page(response, path)["props"]
        self._raise_for(response, path)

    async def _refresh_version(self, location: str) -> None:
        """A full visit of the X-Inertia-Location (portal host only) for the new version."""
        target = _path(location)
        if target is None:
            raise ProviderError("version conflict towards another host")
        _LOGGER.debug("Dimensione: Inertia version changed, reading it again")
        response = await self._send("GET", target, inertia=False)
        if response.status != 200:
            self._raise_for(response, target)
        self._read_version(response, target)

    @staticmethod
    def _raise_for(response: _Response, path: str) -> NoReturn:
        """Raise the error an unusable page answer means."""
        session_over = (
            response.status in _SESSION_OVER
            or (response.redirect and _path(response.location) in _LOGIN_PATHS)
            # The login or code page (HTML) instead of the Inertia JSON.
            or (
                response.status == 200
                and not response.json
                and (_data_page(response.text) or {}).get("component") in _LOGIN_COMPONENTS
            )
        )
        if session_over:
            _LOGGER.warning("Dimensione: session refused (HTTP %s), reauthentication needed", response.status)
            raise ProviderAuthError(f"session refused (HTTP {response.status})")
        raise ProviderError(f"{path}: HTTP {response.status}")
