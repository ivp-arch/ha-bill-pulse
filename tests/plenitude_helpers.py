"""Fake Eni Plenitude backend (Gigya + customer area) for aioclient_mock."""

from __future__ import annotations

import asyncio
import json
import re
from contextvars import ContextVar
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import ClientSession
from homeassistant.helpers.json import json_dumps
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse
from yarl import URL

from custom_components.bill_pulse.providers import plenitude_api as api

FIXTURES = Path(__file__).parent / "fixtures" / "plenitude"
ROME = ZoneInfo("Europe/Rome")

# Personal-looking values present in the fixtures: they must never leak.
PLENITUDE_FIXTURE_SECRETS = [
    "0000000000", "0000000001", "0000000002", "0000000005", "0000000006", "0000000007",
    "3000000001", "4000000001", "4000000002", "IT001E00000000", "00880000000000",
    "000000000009", "Via Finta", "test@example.com", "pw-secret", "lt-", "jwt-",
    "gm-device", "uc-device", "00000000006", "example.invalid", "glt-device", "fw-cookie", "portal-session",
]

# Cookies the current request carries (set by the cookie-aware session below).
_SENT_COOKIES: ContextVar[dict[str, str]] = ContextVar("plenitude_sent_cookies", default={})


def load(name: str):
    return json.loads((FIXTURES / name).read_text())


def gigya_error(code: int) -> dict:
    """A Gigya error answer: HTTP 200 with a non-zero errorCode."""
    return {"errorCode": code, "errorMessage": "Invalid LoginID", "statusCode": code // 1000}


def login_response(n: int) -> dict:
    return {"errorCode": 0, "sessionInfo": {"login_token": f"lt-login-{n}", "expires_in": "2592000"}}


def jwt_response(n: int) -> dict:
    return {"errorCode": 0, "id_token": f"jwt-{n}"}


class FakePlenitude:
    """Route requests by host and path.

    Each queue holds the responses to return in order; the last one repeats.
    A response is a dict (JSON body), an int (HTTP status with an HTML body),
    a str (HTTP 200 with that HTML body), an exception instance (raised by
    the transport) or an async callable returning one of these.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict | None]] = []  # (kind, body)
        self.page: list = [200]
        self.bootstrap: list = [{"errorCode": 0}]
        self.login: list = []
        self.jwt: list = []
        self.jwe: list = [204]
        self.init: list = [load("init.json")]
        self.supplies: list = [load("supplies.json")]
        self.profile: list = [load("profile.json")]
        self.bills: list = [[]]
        self.logins = 0
        self.jwts = 0
        # Meter of the analysis/consumptions views: hourly kWh per day (a
        # value may be None); the month view sums each day present.
        self.hourly: dict[date, list] = {}
        self.gas_months: dict[tuple[int, int], float] = {}
        # Overrides by (view type, day of the request): a full response.
        self.views: dict[tuple[str, date], object] = {}
        self.in_flight = 0
        self.max_in_flight = 0
        # Gigya device binding: login_token -> the gmid cookie its login carried.
        self.devices = 0
        self.bound: dict[str, str | None] = {}
        self.sent: list[tuple[str, dict[str, str]]] = []  # (kind, cookies) per request

    def count(self, kind: str) -> int:
        return sum(1 for k, _ in self.calls if k == kind)

    def kinds(self) -> list[str]:
        return [k for k, _ in self.calls]

    @staticmethod
    def kind(method: str, url) -> str:
        path = url.path
        if url.host == "login.eniplenitude.com":
            return {
                "/accounts.webSdkBootstrap": "bootstrap",
                "/accounts.login": "login",
                "/accounts.getJWT": "jwt",
            }[path]
        if path == "/my-eni":
            return "page"
        if path.endswith("/c360/getJwe"):
            return "jwe"
        if path.endswith("/c360/init"):
            return "init"
        if path.endswith("/lista-forniture"):
            return "supplies"
        if re.search(r"/users/[^/]+/supplies$", path):
            return "profile"
        if path.endswith("/analysis/consumptions"):
            return "consumptions"
        if path.endswith("/bollette"):
            return "bills"
        raise AssertionError(f"unexpected request: {method} {url}")

    def _next(self, queue: list, default):
        if not queue:
            return default
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def _cookies(self, kind: str, sent: dict[str, str], response) -> dict[str, str] | None:
        """Cookies a response sets, as the real hosts do (values are fake)."""
        if kind == "page":
            return {"TS01fake": "fw-cookie"}
        if kind == "bootstrap" and "gmid" not in sent:
            self.devices += 1
            return {"gmid": f"gm-device-{self.devices}", "ucid": f"uc-device-{self.devices}"}
        if kind == "login" and isinstance(response, dict) and not response.get("errorCode"):
            return {"glt_fake": f"glt-device-{self.logins}"}
        if kind == "jwe" and response in (200, 204):
            return {"GYSESSION": "portal-session", "G-GENUI": "portal-session"}
        return None

    async def __call__(self, method, url, data):
        kind = self.kind(method, url)
        sent = dict(_SENT_COOKIES.get())
        self.calls.append((kind, data))
        self.sent.append((kind, sent))
        if kind == "login":
            self.logins += 1
            response = self._next(self.login, login_response(self.logins))
            token = (response.get("sessionInfo") or {}).get("login_token") if isinstance(response, dict) else None
            if token:
                # Gigya ties the session to the device that signed in.
                self.bound[token] = sent.get("gmid")
        elif kind == "jwt":
            self.jwts += 1
            token = (data or {}).get("login_token")
            if token in self.bound and sent.get("gmid") != self.bound[token]:
                response = gigya_error(403005)
            else:
                response = self._next(self.jwt, jwt_response(self.jwts))
        elif kind == "consumptions":
            response = await self._consumptions(data)
        else:
            response = self._next(getattr(self, kind), None)
        if callable(response):
            response = await response()
        if isinstance(response, BaseException):
            raise response
        cookies = self._cookies(kind, sent, response)
        if isinstance(response, int):
            return AiohttpClientMockResponse(
                method, url, status=response, text="" if response == 204 else "<html>error</html>",
                headers={"Content-Type": "text/html"}, cookies=cookies,
            )
        if isinstance(response, bytes):  # raw JSON body, e.g. b"" as the real bill list sends
            return AiohttpClientMockResponse(
                method, url, text=response.decode(), headers={"Content-Type": "application/json; charset=UTF-8"},
                cookies=cookies,
            )
        if isinstance(response, str):
            return AiohttpClientMockResponse(
                method, url, text=response, headers={"Content-Type": "text/html"}, cookies=cookies
            )
        return AiohttpClientMockResponse(
            method, url, json=response, headers={"Content-Type": "application/json;charset=UTF-8"}, cookies=cookies
        )


    async def _consumptions(self, body: dict):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)  # let parallel requests overlap
            view = body["type"]
            if view == "0":
                day = date.fromisoformat(body["endTime"][:10])
            else:
                day = datetime.fromisoformat(body["startTime"].replace("Z", "+00:00")).astimezone(ROME).date()
            if (view, day) in self.views:
                return self.views[(view, day)]
            if view == "0":
                return day_view(day, self.hourly.get(day))
            if view == "2":
                return month_view(day.year, day.month, self.hourly)
            if view == "3":
                return gas_year_view(day.year, self.gas_months)
            raise AssertionError(f"unexpected view {view}")
        finally:
            self.in_flight -= 1

    def day_requests(self) -> list[str]:
        return [b["endTime"][:10] for k, b in self.calls if k == "consumptions" and b["type"] == "0"]

    def views_asked(self) -> list[str]:
        return [b["type"] for k, b in self.calls if k == "consumptions"]


def hours_in(day: date) -> int:
    start = datetime.combine(day, time.min, ROME).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time.min, ROME).astimezone(UTC)
    return int((end - start) / timedelta(hours=1))


def fill(fake: FakePlenitude, year: int, month: int, kwh: float = 1.0, skip: tuple[int, ...] = ()) -> None:
    """Hourly values for every day of a month (the right number of hours, DST included)."""
    day = date(year, month, 1)
    while day.month == month:
        if day.day not in skip:
            fake.hourly[day] = [kwh] * hours_in(day)
        day += timedelta(days=1)


def day_view(day: date, values: list | None) -> dict:
    """Day view (type 0) as the portal gives it; the server's own labels are naive (wrong on DST days)."""
    if not values:
        return {"status": "NO_DATA", "consumptionList": [], "additionalData": []}
    midnight = int(datetime.combine(day, time.min, ROME).timestamp())
    data = [{"name": f"{i:02d}:00", "startTime": midnight + 3600 * i, "consumption": v} for i, v in enumerate(values)]
    return {"status": "DATA", "view": "FIFTEEN_DAILY", "consumptionList": [{"activityId": 0, "data": data}],
            "additionalData": []}


def day_view_without_times(day: date, values: list | None) -> dict:
    """Day view whose entries have no startTime: values that cannot be placed when the count is wrong."""
    view = day_view(day, values)
    for row in view["consumptionList"]:
        for item in row["data"]:
            item.pop("startTime", None)
    return view


def day_view_at(day: date, entries: list[tuple[int, float]]) -> dict:
    """Day view with explicit startTimes: (seconds after local midnight, kWh) per entry."""
    midnight = int(datetime.combine(day, time.min, ROME).timestamp())
    data = [{"name": "??", "startTime": midnight + offset, "consumption": v} for offset, v in entries]
    return {"status": "DATA", "view": "FIFTEEN_DAILY", "consumptionList": [{"activityId": 0, "data": data}],
            "additionalData": []}


# 25 October 2026 as the portal gave it (probe of 2026-12-12): 21 values adding up
# to the day's total in the month view (3.91 kWh). The first is at 00:00Z (02:00
# summer time), then one per hour from 02:00Z to 21:00Z; 22:00Z and 23:00Z of the
# 24th, 01:00Z and 22:00Z have no value.
OCT_25_VALUES = [0.37, 0.143, 0.179, 0.16, 0.156, 0.184, 0.14, 0.198, 0.144, 0.27, 0.172,
                 0.165, 0.182, 0.152, 0.196, 0.143, 0.249, 0.216, 0.147, 0.185, 0.159]
OCT_25 = [(7200, OCT_25_VALUES[0])] + [(7200 + 3600 * (i + 1), v) for i, v in enumerate(OCT_25_VALUES) if i]


def day_view_without_activity(day: date, values: list) -> dict:
    """Day view whose rows carry no activityId (the reference reads the first row)."""
    view = day_view(day, values)
    for row in view["consumptionList"]:
        row.pop("activityId", None)
    return view


def month_view(year: int, month: int, hourly: dict[date, list]) -> dict:
    days = sorted(d for d in hourly if (d.year, d.month) == (year, month))
    if not days:
        return {"status": "NO_DATA", "consumptionList": []}
    total = [
        {"name": f"{d.day:02d}/{d.month:02d}", "consumption": round(sum(v for v in hourly[d] if v is not None), 3)}
        for d in days
    ]
    # An estimated category, to check only activityId 0 is read.
    other = [{"name": item["name"], "consumption": 99.0} for item in total]
    return {"status": "DATA", "view": "MONTHLY", "consumptionList": [
        {"activityId": 2, "activityName": "Standby", "data": other},
        {"activityId": 0, "activityName": "Energia attiva", "data": total},
    ]}


def gas_year_view(year: int, months: dict[tuple[int, int], float]) -> dict:
    entries = [
        {"name": "m", "startTime": int(datetime(year, m, 1, tzinfo=ROME).timestamp()), "endTime": 0,
         "consumption": months.get((year, m), 0.0), "percentage": 0}
        for m in range(1, 13)
    ]
    return {"status": "DATA", "view": "YEARLY", "consumptionList": [], "additionalData": entries}


def _cookie_session(mocker, loop) -> ClientSession:
    """A mocked session that keeps cookies like aiohttp does.

    aioclient_mock replaces the transport, so cookies are neither sent nor
    stored by itself: this sends the jar's cookies for the URL (seen by the
    fake as _SENT_COOKIES) and stores the cookies the response sets.
    """
    session = ClientSession(loop=loop, json_serialize=json_dumps)

    async def request(method, url, **kwargs):
        target = URL(url)
        if kwargs.get("params"):
            target = target.with_query(kwargs["params"])
        sent = {name: morsel.value for name, morsel in session.cookie_jar.filter_cookies(target).items()}
        token = _SENT_COOKIES.set(sent)
        try:
            resp = await mocker.match_request(method, url, **kwargs)
        finally:
            _SENT_COOKIES.reset(token)
        if resp.cookies:
            session.cookie_jar.update_cookies({k: v.value for k, v in resp.cookies.items()}, target)
        return resp

    object.__setattr__(session, "_request", request)
    return session


def install(aioclient_mock) -> FakePlenitude:
    fake = FakePlenitude()
    # Sessions created from now on (by the tests or by the integration) keep cookies.
    aioclient_mock.create_session = lambda loop: _cookie_session(aioclient_mock, loop)
    for host in (api.PORTAL_BASE, api.GIGYA_BASE):
        pattern = re.compile(re.escape(host) + "/")
        aioclient_mock.get(pattern, side_effect=fake)
        aioclient_mock.post(pattern, side_effect=fake)
    return fake


def request_headers(aioclient_mock) -> list[dict]:
    return [dict(h or {}) for _, _, _, h in aioclient_mock.mock_calls]


def make_provider(hass, credentials: dict | None = None):
    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    from custom_components.bill_pulse.providers.plenitude import PlenitudeProvider

    if credentials is None:
        credentials = {"email": " test@example.com ", "password": "pw-secret"}
    return PlenitudeProvider(async_create_clientsession(hass), dict(credentials))
