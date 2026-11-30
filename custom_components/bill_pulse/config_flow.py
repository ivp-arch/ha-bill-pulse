"""Config, reauthentication and options flows."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_ENERGY_PRICE, CONF_EXCLUDED, CONF_PROVIDER, DOMAIN
from .providers import PROVIDERS
from .providers.base import AuthField, OtpExpired, OtpRejected, Provider, ProviderAuthError, ProviderError


def _field_selector(field: AuthField) -> TextSelector:
    kind = TextSelectorType.PASSWORD if field.secret else TextSelectorType.TEXT
    return TextSelector(TextSelectorConfig(type=kind))


class BillPulseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one provider account."""

    VERSION = 1

    def __init__(self) -> None:
        self._provider_key: str | None = None
        # One-time code login in progress: its own client session (cookies) and
        # provider, kept across steps; the credentials (password included) stay
        # only here, in memory, to ask for a new code. Never in the entry.
        self._otp_session: aiohttp.ClientSession | None = None
        self._otp_provider: Provider | None = None
        self._otp_credentials: dict[str, Any] = {}

    def _release(self) -> None:
        """Detach the code login's session and forget its credentials."""
        if self._otp_session is not None:
            self._otp_session.detach()
        self._otp_session = None
        self._otp_provider = None
        self._otp_credentials = {}

    @callback
    def async_remove(self) -> None:
        """The flow is over (finished, aborted or abandoned): release the code login."""
        self._release()

    async def _start_otp(self, provider_cls: type[Provider], credentials: dict[str, Any]) -> dict[str, str]:
        """Start a code login (a code is sent); return the errors (empty: go to the otp step)."""
        if self._otp_session is None:
            self._otp_session = async_create_clientsession(self.hass, auto_cleanup=False)
        self._otp_provider = provider_cls(self._otp_session, credentials)
        try:
            await self._otp_provider.async_start_login()
        except ProviderAuthError:
            self._release()
            return {"base": "invalid_auth"}
        except ProviderError:
            self._release()
            return {"base": "cannot_connect"}
        self._otp_credentials = credentials
        return {}

    async def _async_finish(
        self, provider_cls: type[Provider], account_id: str, stored: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create the entry, or update it in a reauthentication."""
        await self.async_set_unique_id(f"{provider_cls.KEY}_{account_id}")
        if self.source != SOURCE_REAUTH:
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=provider_cls.NAME, data={CONF_PROVIDER: provider_cls.KEY, **stored})
        entry = self._get_reauth_entry()
        self._abort_if_unique_id_mismatch()
        # Replace (not merge): keys the provider no longer stores must disappear.
        data = {CONF_PROVIDER: provider_cls.KEY, **stored}
        changed = data != dict(entry.data)
        # Read before the update: the listener's reload may start (eager task)
        # inside it and drop the listener until the new setup registers one.
        listening = bool(entry.update_listeners)
        result = self.async_update_and_abort(entry, data=data)
        # A loaded entry reloads through its update listener; otherwise
        # (setup failed, no listener) or if nothing changed, reload here.
        if not changed or not listening:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    async def _validate(
        self, provider_cls: type[Provider], credentials: dict[str, Any]
    ) -> tuple[str | None, dict[str, str], dict[str, str]]:
        """Return (account id, errors, credentials the provider wants stored)."""
        own = provider_cls.OWN_SESSION
        session = async_create_clientsession(self.hass, auto_cleanup=False) if own else async_get_clientsession(self.hass)
        provider = provider_cls(session, credentials)
        try:
            account_id = await provider.async_validate()
        except ProviderAuthError:
            return None, {"base": "invalid_auth"}, {}
        except ProviderError:
            return None, {"base": "cannot_connect"}, {}
        finally:
            if own:
                session.detach()
        return account_id, {}, provider.stored_credentials()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._provider_key = user_input[CONF_PROVIDER]
            return await self.async_step_credentials()
        options = [SelectOptionDict(value=key, label=cls.NAME) for key, cls in PROVIDERS.items()]
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_PROVIDER): SelectSelector(SelectSelectorConfig(options=options))}
            ),
        )

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        provider_cls = PROVIDERS[self._provider_key]
        errors: dict[str, str] = {}
        if user_input is not None:
            if provider_cls.OTP:
                errors = await self._start_otp(provider_cls, user_input)
                if not errors:
                    return await self.async_step_otp()
                return self._show_credentials(provider_cls, errors, user_input)
            account_id, errors, stored = await self._validate(provider_cls, user_input)
            if account_id is not None:
                return await self._async_finish(provider_cls, account_id, stored)
        return self._show_credentials(provider_cls, errors, None)

    def _show_credentials(
        self, provider_cls: type[Provider], errors: dict[str, str], previous: dict[str, Any] | None
    ) -> ConfigFlowResult:
        schema = vol.Schema({vol.Required(f.key): _field_selector(f) for f in provider_cls.AUTH_FIELDS})
        if previous:
            # Propose again what was typed, secrets excepted.
            secret = {f.key for f in provider_cls.AUTH_FIELDS if f.secret}
            schema = self.add_suggested_values_to_schema(
                schema, {k: v for k, v in previous.items() if k not in secret}
            )
        return self.async_show_form(
            step_id="credentials",
            data_schema=schema,
            errors=errors,
            description_placeholders={"provider": provider_cls.NAME},
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        provider_cls = PROVIDERS[entry.data[CONF_PROVIDER]]
        errors: dict[str, str] = {}
        if user_input is not None:
            # Only non-secret fields come from the entry: stored secrets (e.g. a
            # rejected refresh token) must not be sent back to the provider.
            credentials = {
                f.key: entry.data[f.key]
                for f in provider_cls.AUTH_FIELDS
                if not f.secret and f.key in entry.data
            } | user_input
            if provider_cls.OTP:
                errors = await self._start_otp(provider_cls, credentials)
                if not errors:
                    return await self.async_step_otp()
                return self._show_reauth(provider_cls, errors)
            account_id, errors, stored = await self._validate(provider_cls, credentials)
            if account_id is not None:
                return await self._async_finish(provider_cls, account_id, stored)
        return self._show_reauth(provider_cls, errors)

    def _show_reauth(self, provider_cls: type[Provider], errors: dict[str, str]) -> ConfigFlowResult:
        secret_fields = [f for f in provider_cls.AUTH_FIELDS if f.secret]
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(f.key): _field_selector(f) for f in secret_fields}),
            errors=errors,
            description_placeholders={"provider": provider_cls.NAME},
        )

    async def async_step_otp(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the one-time code of the login started by the credentials step."""
        provider = self._otp_provider
        assert provider is not None
        provider_cls = type(provider)
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                account_id = await provider.async_complete_login(user_input["code"].strip())
            except (OtpRejected, OtpExpired) as err:
                # The portal's code step is dead: log in again at once, so a new code is sent.
                credentials = self._otp_credentials
                restart_errors = await self._start_otp(provider_cls, credentials)
                if restart_errors:
                    return self._back_to_login(provider_cls, restart_errors, credentials)
                errors = {"base": "invalid_otp" if isinstance(err, OtpRejected) else "otp_expired"}
            except ProviderAuthError:
                return self._back_to_login(provider_cls, {"base": "invalid_auth"}, self._otp_credentials)
            except ProviderError:
                return self._back_to_login(provider_cls, {"base": "cannot_connect"}, self._otp_credentials)
            else:
                stored = provider.stored_credentials()
                self._release()
                return await self._async_finish(provider_cls, account_id, stored)
        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema({vol.Required("code"): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))}),
            errors=errors,
            description_placeholders={"provider": provider_cls.NAME},
        )

    def _back_to_login(
        self, provider_cls: type[Provider], errors: dict[str, str], credentials: dict[str, Any]
    ) -> ConfigFlowResult:
        self._release()
        if self.source == SOURCE_REAUTH:
            return self._show_reauth(provider_cls, errors)
        return self._show_credentials(provider_cls, errors, credentials)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return BillPulseOptionsFlow()


class BillPulseOptionsFlow(OptionsFlow):
    """Choose which supplies to hide; Plenitude: the electricity energy price."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        coordinator = getattr(self.config_entry, "runtime_data", None)
        if coordinator is None:
            return self.async_abort(reason="not_loaded")
        # Plenitude does not show the price in its customer area: the user may enter it.
        with_price = self.config_entry.data[CONF_PROVIDER] == "plenitude"
        if user_input is not None:
            # Return the complete options: async_create_entry replaces them.
            data = {**self.config_entry.options, CONF_EXCLUDED: user_input.get(CONF_EXCLUDED, [])}
            if with_price:
                data.pop(CONF_ENERGY_PRICE, None)
                if user_input.get(CONF_ENERGY_PRICE) is not None:
                    data[CONF_ENERGY_PRICE] = user_input[CONF_ENERGY_PRICE]
            return self.async_create_entry(data=data)
        options = [SelectOptionDict(value=s.key, label=s.label) for s in coordinator.supplies]
        current = self.config_entry.options.get(CONF_EXCLUDED, [])
        fields: dict[Any, Any] = {
            vol.Optional(CONF_EXCLUDED, default=current): SelectSelector(
                SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
            )
        }
        if with_price:
            fields[vol.Optional(CONF_ENERGY_PRICE)] = NumberSelector(
                NumberSelectorConfig(min=0, max=5, step="any", mode=NumberSelectorMode.BOX)
            )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), self.config_entry.options),
        )
