"""Config, reauthentication and options flows."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_EXCLUDED, CONF_PROVIDER, DOMAIN
from .providers import PROVIDERS
from .providers.base import AuthField, Provider, ProviderAuthError, ProviderError


def _field_selector(field: AuthField) -> TextSelector:
    kind = TextSelectorType.PASSWORD if field.secret else TextSelectorType.TEXT
    return TextSelector(TextSelectorConfig(type=kind))


class BillPulseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one provider account."""

    VERSION = 1

    def __init__(self) -> None:
        self._provider_key: str | None = None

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
            account_id, errors, stored = await self._validate(provider_cls, user_input)
            if account_id is not None:
                await self.async_set_unique_id(f"{provider_cls.KEY}_{account_id}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=provider_cls.NAME, data={CONF_PROVIDER: provider_cls.KEY, **stored}
                )
        schema = vol.Schema({vol.Required(f.key): _field_selector(f) for f in provider_cls.AUTH_FIELDS})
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
        secret_fields = [f for f in provider_cls.AUTH_FIELDS if f.secret]
        errors: dict[str, str] = {}
        if user_input is not None:
            # Only non-secret fields come from the entry: stored secrets (e.g. a
            # rejected refresh token) must not be sent back to the provider.
            credentials = {
                f.key: entry.data[f.key]
                for f in provider_cls.AUTH_FIELDS
                if not f.secret and f.key in entry.data
            } | user_input
            account_id, errors, stored = await self._validate(provider_cls, credentials)
            if account_id is not None:
                await self.async_set_unique_id(f"{provider_cls.KEY}_{account_id}")
                self._abort_if_unique_id_mismatch()
                # Replace (not merge): keys the provider no longer stores must disappear.
                data = {CONF_PROVIDER: provider_cls.KEY, **stored}
                changed = data != dict(entry.data)
                result = self.async_update_and_abort(entry, data=data)
                # A loaded entry reloads through its update listener; otherwise
                # (setup failed, no listener) or if nothing changed, reload here.
                if not changed or not entry.update_listeners:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(f.key): _field_selector(f) for f in secret_fields}),
            errors=errors,
            description_placeholders={"provider": provider_cls.NAME},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return BillPulseOptionsFlow()


class BillPulseOptionsFlow(OptionsFlow):
    """Choose which supplies to hide."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        coordinator = getattr(self.config_entry, "runtime_data", None)
        if coordinator is None:
            return self.async_abort(reason="not_loaded")
        if user_input is not None:
            # Return the complete options: async_create_entry replaces them.
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_EXCLUDED: user_input.get(CONF_EXCLUDED, [])}
            )
        options = [SelectOptionDict(value=s.key, label=s.label) for s in coordinator.supplies]
        current = self.config_entry.options.get(CONF_EXCLUDED, [])
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_EXCLUDED, default=current): SelectSelector(
                        SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )
