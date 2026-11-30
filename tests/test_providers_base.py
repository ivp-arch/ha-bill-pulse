"""Provider interface."""

import pytest

from custom_components.bill_pulse.providers.base import (
    Provider,
    ProviderAuthError,
    ProviderError,
)


def test_auth_error_is_provider_error():
    assert issubclass(ProviderAuthError, ProviderError)


def test_incomplete_provider_cannot_be_instantiated():
    class Incomplete(Provider):
        KEY = "x"
        NAME = "X"

        async def async_validate(self): return "x"
        async def async_list_supplies(self): return []
        async def async_fetch_consumption(self, supply): ...
        async def async_fetch_contract(self, supply): ...
        # async_fetch_bill missing

    with pytest.raises(TypeError):
        Incomplete(None, {})


def test_registry_is_a_dict_of_provider_classes():
    from custom_components.bill_pulse.providers import PROVIDERS

    assert all(issubclass(cls, Provider) and cls.KEY == key for key, cls in PROVIDERS.items())


def test_default_stored_credentials_are_a_copy_of_the_credentials():
    from .conftest import FakeProvider

    creds = {"username": "u", "password": "p"}
    provider = FakeProvider(None, creds)
    assert provider.stored_credentials() == creds
    assert provider.stored_credentials() is not creds
    assert provider.on_credentials_update is None


def test_price_readable_by_default():
    from .conftest import FakeProvider

    assert FakeProvider(None, {}).price_readable(None) is True
