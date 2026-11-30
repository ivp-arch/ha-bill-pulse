"""Fake Dimensione customer area (Laravel + Inertia.js) for aioclient_mock.

Built from the shapes the real-login probe of 2026-11-29 saw (plan "Fatti"):
GET /login HTML with data-page and two cookies; POST /login -> 302 /otp;
GET /otp -> auth/VerifyOtp with a 64-character session_token; POST /otp ->
302 /dashboard, or 302 / with props.errors.otp_code on the next GET /otp (the
token is then dead); a wrong X-Inertia-Version -> 409 with X-Inertia-Location;
no session -> 302 /login (HTML).
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from contextvars import ContextVar
from pathlib import Path

from aiohttp import ClientSession
from homeassistant.helpers.json import json_dumps
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse
from yarl import URL

from custom_components.bill_pulse.providers import dimensione_api as api

FIXTURES = Path(__file__).parent / "fixtures" / "dimensione"

EMAIL = "cliente@example.com"
PASSWORD = "pw-secret"
CODE = "482913"
VERSION = "0123456789abcdef0123456789abcdef"  # 32 characters, as the real one

# Personal-looking values present in the fixtures or the fake: they must never leak.
DIMENSIONE_FIXTURE_SECRETS = [
    "Mario Finto", "cliente@example.com", "+39 300 0000000", "FNTMRA80A01H501Z",
    "203.0.113.10", "2001:db8::10", "Via Finta", "pppoe-user-fake", "pppoe-pw-secret",
    "router-admin-fake", "router-pw-secret", "radius-fake-0001", "IT00X0000000000000000000000",
    "sdd-fake", "terms-fake", "FT-FAKE-", "CAUSALE-FAKE-", "pw-secret", "482913",
    "sess-", "xsrf-", "tok-",
    "4400017",  # customer code: only in the entry unique_id
]

PAGES = {
    "/dashboard": ("Dashboard", "dashboard.json"),
    "/fatture": ("InvoicesPage", "invoices.json"),
    "/servizi": ("ActiveServicesPage", "services.json"),
}

# Cookies and headers of the current request (set by the cookie-aware session below).
_SENT_COOKIES: ContextVar[dict[str, str]] = ContextVar("dimensione_sent_cookies", default={})
_SENT_HEADERS: ContextVar[dict[str, str]] = ContextVar("dimensione_sent_headers", default={})


def load(name: str):
    return json.loads((FIXTURES / name).read_text())


def login_html(page: dict) -> str:
    """The HTML of a full visit: the Inertia page in data-page, HTML-escaped as Laravel does."""
    return (
        '<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><title>Area clienti</title></head>'
        f'<body><div id="app" data-page="{html.escape(json.dumps(page), quote=True)}"></div></body></html>'
    )


class FakeDimensione:
    """A Laravel session store bound to the session cookie, plus Inertia pages.

    ``overrides`` maps a path to a queue of responses that replace the normal
    answer (the last one repeats): an int (status with an HTML body), a str
    (HTTP 200 HTML), a dict (Inertia JSON page), bytes (a raw body
    announced as JSON), a tuple (status, headers) or
    an exception instance raised by the transport.
    """

    def __init__(self) -> None:
        self.version = VERSION
        self.sessions: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict | None]] = []  # (method, path, body)
        self.sent: list[tuple[str, dict[str, str], dict[str, str]]] = []  # (path, cookies, headers)
        self.overrides: dict[str, list] = {}
        self.otp_expired = False  # POST /otp answers 302 /login (assumed shape of an expired code)
        self.always_409 = False
        # True: failed forms go back to "/" as if no Referer was sent (the probe's wrong-code shape).
        self.ignore_referer = False
        # (session cookie, XSRF cookie) values set by each answer, in order.
        self.issued: list[tuple[str, str]] = []
        self._ids = 0
        self._encryptions = 0

    def paths(self) -> list[str]:
        return [f"{m.upper()} {p}" for m, p, _ in self.calls]

    # --- session store ------------------------------------------------------------

    def _new_session(self) -> tuple[str, dict]:
        self._ids += 1
        sid = f"sess-{self._ids}"
        state = {"stage": "guest", "token": None, "errors": {}, "csrf": f"xsrf-{self._ids}"}
        self.sessions[sid] = state
        return sid, state

    def expire_all(self) -> None:
        self.sessions.clear()

    # --- dispatch -----------------------------------------------------------------

    async def __call__(self, method, url, data):
        method = method.upper()
        path = url.path
        sent = dict(_SENT_COOKIES.get())
        headers = dict(_SENT_HEADERS.get())
        self.calls.append((method, path, data))
        self.sent.append((path, sent, headers))

        # Laravel encrypts the cookies again on every answer: same session, new value.
        await asyncio.sleep(0)  # let concurrent requests overlap
        sid = (sent.get(api.SESSION_COOKIE) or "").split(".e")[0]
        state = self.sessions.get(sid) if sid else None
        if state is None:
            sid, state = self._new_session()

        if path in self.overrides and self.overrides[path]:
            queue = self.overrides[path]
            response = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(response, BaseException):
                raise response
            return self._reply(method, url, sid, state, response)

        if method == "POST":
            xsrf = headers.get("X-XSRF-TOKEN") or ""
            if not (xsrf.startswith(state["csrf"] + ".e") and xsrf.endswith("=")):
                return self._reply(method, url, sid, state, 419)
            if path == "/login":
                return self._post_login(method, url, sid, state, data or {}, self._back(headers))
            if path == "/otp":
                return self._post_otp(method, url, sid, state, data or {}, self._back(headers))
            raise AssertionError(f"unexpected request: {method} {url}")

        inertia = headers.get("X-Inertia") == "true"
        if inertia and (self.always_409 or headers.get("X-Inertia-Version") != self.version):
            return self._reply(method, url, sid, state, (409, {"X-Inertia-Location": str(url)}))

        if path == "/login":
            if state["stage"] == "auth":
                return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/dashboard"}))
            errors, state["errors"] = state["errors"], {}
            page = self._page("auth/Login", "/login", {**load("login.json"), "errors": errors})
            return self._reply(method, url, sid, state, page if inertia else login_html(page))
        if path == "/otp":
            if state["stage"] == "guest":
                return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/login"}))
            if state["stage"] == "auth":
                return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/dashboard"}))
            errors, state["errors"] = state["errors"], {}
            props = {**load("verify_otp.json"), "session_token": state["token"], "errors": errors}
            page = self._page("auth/VerifyOtp", "/otp", props)
            return self._reply(method, url, sid, state, page if inertia else login_html(page))
        if path in PAGES:
            if state["stage"] != "auth":
                return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/login"}))
            component, fixture = PAGES[path]
            page = self._page(component, path, load(fixture))
            return self._reply(method, url, sid, state, page if inertia else login_html(page))
        raise AssertionError(f"unexpected request: {method} {url}")

    def _page(self, component: str, path: str, props: dict) -> dict:
        return {"component": component, "props": props, "url": path, "version": self.version,
                "clearHistory": False, "encryptHistory": False}

    def _back(self, headers: dict[str, str]) -> str:
        """Where Laravel's back() sends a failed form: the Referer, else "/"."""
        referer = None if self.ignore_referer else headers.get("Referer")
        return f"{api.BASE}{URL(referer).path}" if referer else f"{api.BASE}/"

    def _post_login(self, method, url, sid, state, body, back):
        if body.get("email") == EMAIL and body.get("password") == PASSWORD and body.get("remember") is True:
            state["stage"] = "otp"
            state["token"] = f"tok-{sid}".ljust(64, "x")
            return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/otp"}))
        state["errors"] = {"email": "Queste credenziali non corrispondono."}
        return self._reply(method, url, sid, state, (302, {"Location": back}))

    def _post_otp(self, method, url, sid, state, body, back):
        if state["stage"] != "otp":
            return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/login"}))
        if self.otp_expired:
            state.update(stage="guest", token=None)
            return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/login"}))
        if state["token"] and body.get("session_token") == state["token"] and body.get("otp_code") == CODE:
            # Laravel regenerates the session id at login: new cookie values.
            del self.sessions[sid]
            sid, state = self._new_session()
            state["stage"] = "auth"
            return self._reply(method, url, sid, state, (302, {"Location": f"{api.BASE}/dashboard"}))
        # Probe: after a wrong code the token is dead (the right code no longer works).
        state["token"] = None
        state["errors"] = {"otp_code": "Il codice inserito non è valido."}
        return self._reply(method, url, sid, state, (302, {"Location": back}))

    def _reply(self, method, url, sid, state, response):
        # Every answer renews both cookies (max-age 7200).
        self._encryptions += 1
        cookies = {
            api.SESSION_COOKIE: f"{sid}.e{self._encryptions}",
            api.XSRF_COOKIE: f"{state['csrf']}.e{self._encryptions}%3D",
        }
        self.issued.append((cookies[api.SESSION_COOKIE], cookies[api.XSRF_COOKIE]))
        if isinstance(response, tuple):
            status, extra = response
            return AiohttpClientMockResponse(
                method, url, status=status, text="", headers={"Content-Type": "text/html; charset=UTF-8", **extra},
                cookies=cookies,
            )
        if isinstance(response, int):
            return AiohttpClientMockResponse(
                method, url, status=response, text="<html>error</html>",
                headers={"Content-Type": "text/html; charset=UTF-8"}, cookies=cookies,
            )
        if isinstance(response, str):
            return AiohttpClientMockResponse(
                method, url, text=response, headers={"Content-Type": "text/html; charset=UTF-8"}, cookies=cookies
            )
        if isinstance(response, bytes):  # raw body announced as JSON
            return AiohttpClientMockResponse(
                method, url, text=response.decode(), headers={"Content-Type": "application/json"}, cookies=cookies
            )
        return AiohttpClientMockResponse(
            method, url, json=response,
            headers={"Content-Type": "application/json", "X-Inertia": "true", "Vary": "X-Inertia"},
            cookies=cookies,
        )


def _cookie_session(mocker, loop) -> ClientSession:
    """A mocked session that keeps cookies like aiohttp does and lets the fake see headers."""
    session = ClientSession(loop=loop, json_serialize=json_dumps)

    async def request(method, url, **kwargs):
        target = URL(url)
        sent = {name: morsel.value for name, morsel in session.cookie_jar.filter_cookies(target).items()}
        cookie_token = _SENT_COOKIES.set(sent)
        header_token = _SENT_HEADERS.set(dict(kwargs.get("headers") or {}))
        try:
            resp = await mocker.match_request(method, url, **kwargs)
        finally:
            _SENT_COOKIES.reset(cookie_token)
            _SENT_HEADERS.reset(header_token)
        if resp.cookies:
            session.cookie_jar.update_cookies({k: v.value for k, v in resp.cookies.items()}, target)
        return resp

    object.__setattr__(session, "_request", request)
    return session


def install(aioclient_mock) -> FakeDimensione:
    fake = FakeDimensione()
    # Sessions created from now on (by the tests or by the integration) keep cookies.
    aioclient_mock.create_session = lambda loop: _cookie_session(aioclient_mock, loop)
    pattern = re.compile(re.escape(api.BASE) + "/")
    aioclient_mock.get(pattern, side_effect=fake)
    aioclient_mock.post(pattern, side_effect=fake)
    return fake


def new_session(hass) -> ClientSession:
    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    return async_create_clientsession(hass)


async def logged_in_client(hass):
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    await client.complete_login(CODE)
    return client
