"""Config flow and reauthentication with a one-time code (Dimensione)."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse import config_flow
from custom_components.bill_pulse.const import DOMAIN
from custom_components.bill_pulse.providers import dimensione_api as api
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError

from .dimensione_helpers import CODE, EMAIL, PASSWORD, install

ACCOUNT = "4400017"
UNIQUE_ID = f"dimensione_{ACCOUNT}"


class SessionSpy:
    """Records the client sessions the flow creates and whether each was detached."""

    def __init__(self) -> None:
        self.sessions = []

    def install(self, monkeypatch):
        original = config_flow.async_create_clientsession

        def create(hass, *args, **kwargs):
            session = original(hass, *args, **kwargs)
            detach = session.detach
            record = {"detached": False}

            def tracked_detach():
                record["detached"] = True
                detach()

            object.__setattr__(session, "detach", tracked_detach)
            self.sessions.append(record)
            return session

        monkeypatch.setattr(config_flow, "async_create_clientsession", create)
        return self

    @property
    def all_detached(self) -> bool:
        return bool(self.sessions) and all(s["detached"] for s in self.sessions)


async def start_otp(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "dimensione"})
    assert result["step_id"] == "credentials"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "otp"
    assert result["description_placeholders"] == {"provider": "Dimensione"}
    assert list(result["data_schema"].schema) == ["code"]
    return result


def summary_entities(hass, entry):
    registry = er.async_get(hass)
    return [e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
            if e.unique_id.endswith("_summary")]


async def test_full_flow_loads_the_entry_without_reauth(hass, aioclient_mock, monkeypatch):
    """Review Focus 4: the first setup works with only the stored credentials (setup not patched)."""
    fake = install(aioclient_mock)
    spy = SessionSpy().install(monkeypatch)
    result = await start_otp(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dimensione"
    entry = result["result"]
    assert entry.unique_id == UNIQUE_ID
    assert set(entry.data) == {"provider", "email", "session_cookies", "signed_in_at"}
    assert entry.data["email"] == EMAIL
    assert PASSWORD not in str(entry.data) and CODE not in str(entry.data)
    assert {c["name"] for c in entry.data["session_cookies"]} == {api.SESSION_COOKIE, api.XSRF_COOKIE}

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert not [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth"]
    entities = summary_entities(hass, entry)
    assert len(entities) == 1 and hass.states.get(entities[0].entity_id) is not None
    assert spy.all_detached
    assert fake.paths().count("POST /login") == 1


async def test_wrong_code_sends_a_new_one_then_the_right_code_works(hass, aioclient_mock, monkeypatch):
    fake = install(aioclient_mock)
    spy = SessionSpy().install(monkeypatch)
    result = await start_otp(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "otp"
    assert result["errors"] == {"base": "invalid_otp"}
    # A new login (new code sent) right after the wrong code, with the password kept in the flow.
    assert fake.paths().count("POST /login") == 2
    with patch("custom_components.bill_pulse.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "password" not in result["data"]
    assert len(spy.sessions) == 1 and spy.all_detached


async def test_expired_code_sends_a_new_one(hass, aioclient_mock):
    fake = install(aioclient_mock)
    result = await start_otp(hass)
    fake.otp_expired = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["step_id"] == "otp" and result["errors"] == {"base": "otp_expired"}
    assert fake.paths().count("POST /login") == 2
    fake.otp_expired = False
    with patch("custom_components.bill_pulse.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_failed_restart_goes_back_to_credentials_with_the_email(hass, aioclient_mock):
    fake = install(aioclient_mock)
    result = await start_otp(hass)
    fake.overrides["/login"] = [500]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["step_id"] == "credentials" and result["errors"] == {"base": "cannot_connect"}
    suggested = {str(k): k.description.get("suggested_value") for k in result["data_schema"].schema
                 if k.description}
    assert suggested.get("email") == EMAIL and "password" not in suggested


async def test_rejected_restart_goes_back_to_credentials(hass, aioclient_mock):
    install(aioclient_mock)
    result = await start_otp(hass)
    with patch("custom_components.bill_pulse.providers.dimensione.DimensioneProvider.async_start_login",
               side_effect=ProviderAuthError("rejected")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["step_id"] == "credentials" and result["errors"] == {"base": "invalid_auth"}


async def test_connection_error_on_the_code_goes_back_to_credentials(hass, aioclient_mock):
    install(aioclient_mock)
    result = await start_otp(hass)
    with patch("custom_components.bill_pulse.providers.dimensione.DimensioneProvider.async_complete_login",
               side_effect=ProviderError("down")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["step_id"] == "credentials" and result["errors"] == {"base": "cannot_connect"}


async def test_wrong_password_stays_on_credentials(hass, aioclient_mock, monkeypatch):
    install(aioclient_mock)
    spy = SessionSpy().install(monkeypatch)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"provider": "dimensione"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": "wrong"})
    assert result["step_id"] == "credentials" and result["errors"] == {"base": "invalid_auth"}
    assert spy.all_detached


async def test_abandoned_flow_detaches_its_session(hass, aioclient_mock, monkeypatch):
    """Review Focus 3: a flow left at the code step releases its client session."""
    install(aioclient_mock)
    spy = SessionSpy().install(monkeypatch)
    result = await start_otp(hass)
    assert not spy.all_detached
    hass.config_entries.flow.async_abort(result["flow_id"])
    assert spy.all_detached


async def test_duplicate_account_aborts_and_detaches(hass, aioclient_mock, monkeypatch):
    install(aioclient_mock)
    spy = SessionSpy().install(monkeypatch)
    MockConfigEntry(domain=DOMAIN, unique_id=UNIQUE_ID, data={"provider": "dimensione"}).add_to_hass(hass)
    result = await start_otp(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert spy.all_detached


def _expired_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UNIQUE_ID, title="Dimensione",
        data={"provider": "dimensione", "email": EMAIL,
              "session_cookies": [{"name": api.SESSION_COOKIE, "value": "sess-old.e1"},
                                  {"name": api.XSRF_COOKIE, "value": "xsrf-old.e1%3D"}],
              "signed_in_at": "2026-11-01T08:00:00+00:00"})
    entry.add_to_hass(hass)
    return entry


async def test_reauth_with_password_and_code_reloads_once(hass, aioclient_mock, monkeypatch):
    install(aioclient_mock)
    entry = _expired_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    spy = SessionSpy().install(monkeypatch)
    result = next(f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth")
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["step_id"] == "reauth_confirm"
    assert list(result["data_schema"].schema) == ["password"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    assert result["step_id"] == "otp"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["step_id"] == "otp" and result["errors"] == {"base": "invalid_otp"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert set(entry.data) == {"provider", "email", "session_cookies", "signed_in_at"}
    assert entry.data["email"] == EMAIL and PASSWORD not in str(entry.data)
    assert entry.data["session_cookies"][0]["value"] != "sess-old.e1"
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert spy.all_detached


async def test_reauth_of_a_loaded_entry_goes_through_the_listener(hass, aioclient_mock):
    fake = install(aioclient_mock)
    result = await start_otp(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    await hass.async_block_till_done()
    entry = result["result"]
    coordinator = entry.runtime_data
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    result = next(f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    with patch.object(hass.config_entries, "async_schedule_reload") as scheduled:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    scheduled.assert_not_called()  # new cookies: the update listener reloads
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.runtime_data is not coordinator
    assert fake.paths().count("POST /otp") == 2


async def test_reauth_with_wrong_password_stays_on_reauth_confirm(hass, aioclient_mock):
    install(aioclient_mock)
    entry = _expired_entry(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "wrong"})
    assert result["step_id"] == "reauth_confirm" and result["errors"] == {"base": "invalid_auth"}


async def test_reauth_restart_failure_goes_back_to_reauth_confirm(hass, aioclient_mock):
    fake = install(aioclient_mock)
    entry = _expired_entry(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    fake.overrides["/login"] = [500]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["step_id"] == "reauth_confirm" and result["errors"] == {"base": "cannot_connect"}


async def test_reauth_with_another_account_aborts(hass, aioclient_mock):
    install(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="dimensione_other", data={"provider": "dimensione", "email": EMAIL})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "unique_id_mismatch"
    assert dict(entry.data) == {"provider": "dimensione", "email": EMAIL}


def test_otp_texts_are_translated():
    import json
    from pathlib import Path

    base = Path(config_flow.__file__).parent
    strings = json.loads((base / "strings.json").read_text())
    it = json.loads((base / "translations" / "it.json").read_text())
    en = json.loads((base / "translations" / "en.json").read_text())
    assert strings == it
    assert strings["config"]["step"]["otp"] == {
        "title": "Codice di verifica",
        "description": "Inserisci il codice che {provider} ti ha inviato.",
        "data": {"code": "Codice"},
    }
    assert strings["config"]["error"]["invalid_otp"] == "Codice non valido: te ne abbiamo inviato uno nuovo."
    assert strings["config"]["error"]["otp_expired"] == "Codice scaduto: te ne abbiamo inviato uno nuovo."
    assert set(en["config"]["step"]["otp"]["data"]) == {"code"}
    assert {"invalid_otp", "otp_expired"} <= set(en["config"]["error"])
