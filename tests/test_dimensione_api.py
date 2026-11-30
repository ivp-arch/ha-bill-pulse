"""Dimensione portal client: login with password and one-time code, Inertia pages, session."""

import asyncio
import logging
from urllib.parse import unquote

import pytest
from aiohttp import ClientConnectionError

from custom_components.bill_pulse.providers import dimensione_api as api
from custom_components.bill_pulse.providers.base import (
    OtpExpired,
    OtpRejected,
    ProviderAuthError,
    ProviderError,
)

from .dimensione_helpers import (
    CODE,
    DIMENSIONE_FIXTURE_SECRETS,
    EMAIL,
    PASSWORD,
    VERSION,
    install,
    load,
    login_html,
    logged_in_client,
    new_session,
)


def test_otp_errors_are_provider_errors_not_auth_errors():
    assert issubclass(OtpRejected, ProviderError)
    assert issubclass(OtpExpired, ProviderError)
    assert not issubclass(OtpRejected, ProviderAuthError)
    assert not issubclass(OtpExpired, ProviderAuthError)


# --- login ----------------------------------------------------------------------------


async def test_login_with_password_and_code(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))

    await client.start_login(EMAIL, PASSWORD)
    await client.complete_login(CODE)

    assert fake.paths() == ["GET /login", "POST /login", "GET /otp", "POST /otp"]
    assert fake.calls[1][2] == {"email": EMAIL, "password": PASSWORD, "remember": True}
    token = fake.calls[3][2]["session_token"]
    assert len(token) == 64
    assert fake.calls[3][2] == {"session_token": token, "otp_code": CODE}
    # Only the two cookies, from the regenerated session after the code.
    session_value, xsrf_value = fake.issued[-1]
    assert session_value.startswith("sess-2.")
    assert client.stored_cookies() == [
        {"name": api.SESSION_COOKIE, "value": session_value},
        {"name": api.XSRF_COOKIE, "value": xsrf_value},
    ]
    assert (await client.page("/dashboard")) == load("dashboard.json")


async def test_requests_look_like_the_inertia_app(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    await client.page("/servizi")

    for path, _, headers in fake.sent:
        assert headers["User-Agent"].startswith("Mozilla/5.0")
        assert "Accept" in headers
    _, _, login_post = fake.sent[1]
    assert login_post["X-Inertia"] == "true"
    assert login_post["X-Requested-With"] == "XMLHttpRequest"
    assert login_post["X-Inertia-Version"] == VERSION  # read from data-page of GET /login
    assert login_post["X-XSRF-TOKEN"] == unquote(fake.issued[0][1])  # the cookie, URL-decoded
    assert login_post["Content-Type"] == "application/json"
    # The Referer of the form actually submitted (Laravel's back() goes there first).
    assert login_post["Referer"] == f"{api.BASE}/login"
    assert fake.sent[2][2]["Referer"] == f"{api.BASE}/login"  # GET /otp after the login form
    assert fake.sent[3][2]["Referer"] == f"{api.BASE}/otp"  # POST /otp
    _, _, page_get = fake.sent[-1]
    assert page_get["X-Inertia"] == "true"
    assert page_get["X-Inertia-Version"] == VERSION
    assert page_get["Referer"] == f"{api.BASE}/servizi"
    assert page_get["X-XSRF-TOKEN"] == unquote(fake.issued[-2][1])


async def test_xsrf_header_follows_the_latest_cookie(hass, aioclient_mock):
    """Every answer encrypts the cookies again: the header is the newest jar value."""
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    for path in ("/dashboard", "/fatture", "/servizi"):
        before = len(fake.issued)
        await client.page(path)
        assert fake.sent[-1][2]["X-XSRF-TOKEN"] == unquote(fake.issued[before - 1][1])
    assert len({xsrf for _, xsrf in fake.issued}) == len(fake.issued)  # really rotated


async def test_login_time_cookies_still_work_after_rotations(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    stored = client.stored_cookies()
    for path in ("/dashboard", "/fatture", "/servizi"):
        await client.page(path)
    assert fake.issued[-1][0] != stored[0]["value"]
    assert client.stored_cookies() == stored  # kept once, at login

    fresh = api.DimensioneClient(new_session(hass), stored)
    assert (await fresh.page("/servizi")) == load("services.json")
    assert fake.sent[-3][1][api.SESSION_COOKIE] == stored[0]["value"]


async def test_start_login_begins_a_new_portal_session(hass, aioclient_mock):
    """Old cookies are dropped: a live session would turn GET /login into a redirect."""
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)

    await client.start_login(EMAIL, PASSWORD)
    await client.complete_login(CODE)

    assert fake.sent[4][1] == {}  # second GET /login sent no cookies
    assert client.stored_cookies()[0]["value"].startswith("sess-4.")


async def test_start_login_forgets_the_previous_cookies(hass, aioclient_mock):
    install(aioclient_mock)
    client = await logged_in_client(hass)
    with pytest.raises(ProviderAuthError):
        await client.start_login(EMAIL, "wrong")
    assert client.stored_cookies() == []


async def test_rejected_credentials(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))

    with pytest.raises(ProviderAuthError):
        await client.start_login(EMAIL, "wrong")

    assert fake.paths() == ["GET /login", "POST /login", "GET /login"]
    with pytest.raises(ProviderError):
        await client.complete_login(CODE)  # no code step in progress


async def test_rejected_credentials_sent_back_to_the_root(hass, aioclient_mock):
    """Without a usable Referer back() goes to "/": the errors are still read on /login."""
    fake = install(aioclient_mock)
    fake.ignore_referer = True
    client = api.DimensioneClient(new_session(hass))

    with pytest.raises(ProviderAuthError):
        await client.start_login(EMAIL, "wrong")

    assert fake.paths() == ["GET /login", "POST /login", "GET /login"]


async def test_wrong_code_sent_back_to_the_root(hass, aioclient_mock):
    """The probe's shape: 302 / after a wrong code, errors on the next GET /otp."""
    fake = install(aioclient_mock)
    fake.ignore_referer = True
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    with pytest.raises(OtpRejected):
        await client.complete_login("000000")
    assert fake.paths()[-2:] == ["POST /otp", "GET /otp"]


async def test_login_page_without_data_page(hass, aioclient_mock):
    fake = install(aioclient_mock)
    fake.overrides["/login"] = ["<html><body>Manutenzione</body></html>"]
    with pytest.raises(ProviderError) as err:
        await api.DimensioneClient(new_session(hass)).start_login(EMAIL, PASSWORD)
    assert not isinstance(err.value, ProviderAuthError)


async def test_login_server_error_is_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    fake.overrides["/otp"] = [500]
    with pytest.raises(ProviderError) as err:
        await client.complete_login(CODE)
    assert type(err.value) is ProviderError


async def test_wrong_code_then_new_login_then_right_code(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)

    with pytest.raises(OtpRejected):
        await client.complete_login("000000")
    assert fake.paths()[-2:] == ["POST /otp", "GET /otp"]
    assert client.stored_cookies() == []

    # The token is dead after a wrong code: another try needs a new login.
    calls = len(fake.calls)
    with pytest.raises(ProviderError) as err:
        await client.complete_login(CODE)
    assert type(err.value) is ProviderError
    assert len(fake.calls) == calls  # nothing sent

    await client.start_login(EMAIL, PASSWORD)
    await client.complete_login(CODE)
    assert (await client.page("/fatture")) == load("invoices.json")


async def test_expired_code(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    fake.otp_expired = True

    with pytest.raises(OtpExpired):
        await client.complete_login(CODE)
    assert client.stored_cookies() == []


async def test_code_page_expired_419_is_expired_code(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    fake.overrides["/otp"] = [419]
    with pytest.raises(OtpExpired):
        await client.complete_login(CODE)


async def test_code_session_lost_after_error_is_expired_code(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    fake.overrides["/otp"] = [(302, {"Location": f"{api.BASE}/"}), (302, {"Location": f"{api.BASE}/login"})]
    with pytest.raises(OtpExpired):
        await client.complete_login(CODE)


# --- pages and session ---------------------------------------------------------------


async def test_pages_return_props(hass, aioclient_mock):
    install(aioclient_mock)
    client = await logged_in_client(hass)
    assert (await client.page("/servizi")) == load("services.json")
    assert (await client.page("/fatture")) == load("invoices.json")


async def test_cookies_restored_in_a_new_session(hass, aioclient_mock):
    fake = install(aioclient_mock)
    stored = (await logged_in_client(hass)).stored_cookies()

    client = api.DimensioneClient(new_session(hass), stored)
    assert client.stored_cookies() == stored
    assert (await client.page("/dashboard")) == load("dashboard.json")
    # The fake binds the session to the cookie: the restored one was sent.
    assert fake.sent[-3][1][api.SESSION_COOKIE] == stored[0]["value"]
    # First request without a known version: 409, version from the page, repeat.
    assert fake.paths()[-3:] == ["GET /dashboard", "GET /dashboard", "GET /dashboard"]


async def test_untrusted_stored_cookies_are_filtered(hass, aioclient_mock):
    install(aioclient_mock)
    stored = [
        {"name": api.SESSION_COOKIE, "value": "sess-9"},
        {"name": "other", "value": "x"},
        {"name": api.XSRF_COOKIE},
        "junk",
        {"name": api.XSRF_COOKIE, "value": 3},
    ]
    client = api.DimensioneClient(new_session(hass), stored)
    assert client.stored_cookies() == [{"name": api.SESSION_COOKIE, "value": "sess-9"}]
    assert api.DimensioneClient(new_session(hass), {"a": 1}).stored_cookies() == []


async def test_no_cookies_means_session_refused(hass, aioclient_mock):
    install(aioclient_mock)
    with pytest.raises(ProviderAuthError):
        await api.DimensioneClient(new_session(hass)).page("/dashboard")


async def test_expired_session_redirect_to_login(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.expire_all()
    calls = len(fake.calls)
    with pytest.raises(ProviderAuthError):
        await client.page("/dashboard")
    assert fake.paths()[calls:] == ["GET /dashboard"]  # no silent login, no loop


@pytest.mark.parametrize(
    "answer",
    [
        401,
        419,
        login_html({"component": "auth/Login", "props": {}, "url": "/login", "version": VERSION}),
        login_html({"component": "auth/VerifyOtp", "props": {}, "url": "/otp", "version": VERSION}),
        (302, {"Location": "/otp"}),
    ],
    ids=["401", "419", "html-login", "html-otp", "redirect-otp"],
)
async def test_expired_session_shapes(hass, aioclient_mock, answer):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.overrides["/dashboard"] = [answer]
    calls = len(fake.calls)
    with pytest.raises(ProviderAuthError):
        await client.page("/dashboard")
    assert len(fake.calls) == calls + 1


@pytest.mark.parametrize(
    "answer",
    [500, 503, 404, (302, {"Location": "https://elsewhere.example/"}), {"props": {}}, {"component": "X"},
     ClientConnectionError(), TimeoutError(), "<html><body>Manutenzione</body></html>",
     login_html({"component": "Dashboard", "props": {}, "url": "/dashboard", "version": VERSION}),
     (302, {"Location": "http://[bad"})],
    ids=["500", "503", "404", "foreign-redirect", "no-component", "no-props", "network", "timeout",
         "html-no-data-page", "html-other-page", "malformed-location"],
)
async def test_other_failures_are_transient(hass, aioclient_mock, answer):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.overrides["/dashboard"] = [answer]
    with pytest.raises(ProviderError) as err:
        await client.page("/dashboard")
    assert type(err.value) is ProviderError


async def test_invalid_json_is_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.overrides["/dashboard"] = [b"{not json"]
    with pytest.raises(ProviderError) as err:
        await client.page("/dashboard")
    assert type(err.value) is ProviderError


async def test_new_version_once_then_repeat(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    await client.page("/dashboard")
    fake.version = "fedcba9876543210fedcba9876543210"
    calls = len(fake.calls)

    assert (await client.page("/servizi")) == load("services.json")

    assert fake.paths()[calls:] == ["GET /servizi", "GET /servizi", "GET /servizi"]
    refresh = fake.sent[calls + 1][2]
    assert "X-Inertia" not in refresh  # a full visit, for data-page
    assert fake.sent[-1][2]["X-Inertia-Version"] == fake.version
    # The version is kept for the next pages.
    calls = len(fake.calls)
    await client.page("/fatture")
    assert fake.paths()[calls:] == ["GET /fatture"]


async def test_version_conflict_twice_is_transient(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.always_409 = True
    calls = len(fake.calls)
    with pytest.raises(ProviderError) as err:
        await client.page("/dashboard")
    assert type(err.value) is ProviderError
    assert len(fake.calls) - calls == 3  # page, refresh, page: no loop


async def test_version_refresh_finding_no_session(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    fake.overrides["/dashboard"] = [
        (409, {"X-Inertia-Location": f"{api.BASE}/dashboard"}),
        (302, {"Location": f"{api.BASE}/login"}),
    ]
    with pytest.raises(ProviderAuthError):
        await client.page("/dashboard")


# --- privacy -----------------------------------------------------------------------------


async def test_logs_hold_no_cookie_values_or_personal_data(hass, aioclient_mock, caplog):
    caplog.set_level(logging.DEBUG, logger="custom_components.bill_pulse")
    fake = install(aioclient_mock)
    client = api.DimensioneClient(new_session(hass))
    await client.start_login(EMAIL, PASSWORD)
    with pytest.raises(OtpRejected) as rejected:
        await client.complete_login("000000")
    await client.start_login(EMAIL, PASSWORD)
    await client.complete_login(CODE)
    for path in ("/dashboard", "/fatture", "/servizi"):
        await client.page(path)
    fake.expire_all()
    with pytest.raises(ProviderAuthError) as refused:
        await client.page("/dashboard")
    restored = api.DimensioneClient(new_session(hass), [{"name": api.SESSION_COOKIE, "value": "sess-secret"}])
    with pytest.raises(ProviderAuthError):
        await restored.page("/dashboard")

    text = caplog.text + str(rejected.value) + str(refused.value)
    assert "Dimensione" in caplog.text  # something was logged
    for secret in [*DIMENSIONE_FIXTURE_SECRETS, "sess-secret", "000000"]:
        assert secret not in text, secret


def test_malformed_location_has_no_path():
    assert api._path("http://[bad") is None
    assert api._path("https://elsewhere.example/login") is None
    assert api._path(f"{api.BASE}/otp?x=1") == "/otp"
    assert api._path("/login") == "/login"


def test_stored_cookie_values_are_token_characters():
    for value in ("a/b", "a=b", "a:b", "a b", 'a"b', "a;b", ""):
        assert api._stored([{"name": api.SESSION_COOKIE, "value": value}]) == [], value
    good = "eyJpdiI6IkFC%3D%3D"
    assert api._stored([{"name": api.XSRF_COOKIE, "value": good}]) == [{"name": api.XSRF_COOKIE, "value": good}]


async def test_concurrent_pages_refresh_the_version_once(hass, aioclient_mock):
    fake = install(aioclient_mock)
    client = await logged_in_client(hass)
    await client.page("/dashboard")
    fake.version = "fedcba9876543210fedcba9876543210"
    calls = len(fake.sent)

    results = await asyncio.gather(client.page("/servizi"), client.page("/fatture"))

    assert results == [load("services.json"), load("invoices.json")]
    full_visits = [path for path, _, headers in fake.sent[calls:] if "X-Inertia" not in headers]
    assert len(full_visits) == 1
