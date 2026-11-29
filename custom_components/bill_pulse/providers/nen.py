"""NeN (nen.it) provider.

Login, endpoints and response shapes adapted from nen-hacs-component
(https://github.com/abonforti/nen-hacs-component, MIT License, see NOTICE).
NeN's API is unofficial and undocumented: it may change without notice.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, timedelta
from typing import Any

import aiohttp

from ..models import (
    Bill,
    BillStatus,
    Consumption,
    Contract,
    Granularity,
    Supply,
    SupplyStatus,
    Utility,
)
from .base import AuthField, Provider, ProviderAuthError, ProviderError

_LOGGER = logging.getLogger(__name__)

# Public identifiers taken from NeN's frontend bundle (not secrets).
COGNITO_USER_POOL_ID = "eu-central-1_zGQHXW8Qs"
COGNITO_CLIENT_ID = "47pks374hb18qs9u050v2ecpl8"
API_BASE_URL = "https://prod.api.nen.it"

# Cognito error codes meaning the stored credentials no longer work. Anything
# else (network, AWS outage) is transient and must not ask for the password.
_CREDENTIAL_ERRORS = frozenset(
    {
        "NotAuthorizedException",
        "UserNotFoundException",
        "PasswordResetRequiredException",
        "UserNotConfirmedException",
    }
)

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_TOKEN_LIFETIME = 55 * 60  # ID tokens last 60 minutes; refresh a bit earlier.
_UTILITY = {"EE": Utility.ELECTRICITY, "GA": Utility.GAS}
_UNIT = {Utility.ELECTRICITY: "kWh", Utility.GAS: "m³"}
_LABEL = {Utility.ELECTRICITY: "Electricity", Utility.GAS: "Gas"}
_BILL_STATUS = {"PAY_OK": BillStatus.PAID}


def _make_cognito(username: str):
    """Create the Cognito client (replaced in tests)."""
    from pycognito import Cognito

    return Cognito(COGNITO_USER_POOL_ID, COGNITO_CLIENT_ID, username=username)


_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def _month_period(label: str | None) -> str | None:
    """Convert NeN's "Dec, 2025" label to "2025-12" (fixed table: no locale)."""
    if not isinstance(label, str):
        return None
    month, sep, year = (part.strip() for part in label.partition(","))
    if not sep or month not in _MONTHS or not (year.isdigit() and len(year) == 4):
        return None
    return f"{year}-{_MONTHS[month]:02d}"


def parse_number(value: Any) -> float | None:
    """Parse numbers as NeN sends them ("0,13943", 12.5, "" or null)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


class NenProvider(Provider):
    KEY = "nen"
    NAME = "NeN"
    AUTH_FIELDS = (AuthField("username", False), AuthField("password", True))
    POLL_INTERVAL = timedelta(hours=6)

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, str]) -> None:
        super().__init__(session, credentials)
        self._username = credentials.get("username", "").strip()
        self._token: str | None = None
        self._token_expiry = 0.0
        # Per-update caches, reset by async_list_supplies.
        self._bills: dict[str, list[dict]] = {}
        self._consumption_raw: dict[str, dict] = {}

    # --- auth -------------------------------------------------------------

    def _login_sync(self) -> str:
        from botocore.exceptions import ClientError

        cognito = _make_cognito(self._username)
        try:
            cognito.authenticate(password=self._credentials.get("password", ""))
        except ClientError as err:
            code = err.response.get("Error", {}).get("Code", "")
            if code in _CREDENTIAL_ERRORS:
                raise ProviderAuthError(f"credentials rejected ({code})") from err
            raise ProviderError(f"authentication failed ({code})") from err
        if not cognito.id_token:
            raise ProviderError("authentication returned no token")
        return cognito.id_token

    async def _ensure_token(self) -> str:
        if self._token and time.monotonic() < self._token_expiry:
            return self._token
        loop = asyncio.get_running_loop()
        try:
            token = await loop.run_in_executor(None, self._login_sync)
        except ProviderError:
            raise
        except Exception as err:  # noqa: BLE001 - network or AWS failure
            raise ProviderError(f"authentication unavailable: {type(err).__name__}") from err
        self._token = token
        self._token_expiry = time.monotonic() + _TOKEN_LIFETIME
        return token

    async def _get(self, path: str, *, raw_auth: bool = False, params: dict | None = None) -> Any:
        for attempt in (1, 2):
            token = await self._ensure_token()
            headers = {
                "Authorization": token if raw_auth else f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Origin": "https://nen.it",
                "Referer": "https://nen.it/",
            }
            try:
                async with self._session.get(
                    f"{API_BASE_URL}{path}", headers=headers, params=params, timeout=_TIMEOUT
                ) as resp:
                    if resp.status == 401 and attempt == 1:
                        self._token = None  # expired: log in again once
                        continue
                    if resp.status >= 400:
                        raise ProviderError(f"HTTP {resp.status} on {path.split('/')[1]}")
                    return await resp.json()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise ProviderError(f"request failed: {type(err).__name__}") from err
            except ValueError as err:  # invalid JSON
                raise ProviderError("invalid response") from err
        raise ProviderError("unauthorized after re-login")

    # --- interface ---------------------------------------------------------

    async def async_validate(self) -> str:
        await self._ensure_token()
        return self._username.lower()

    async def async_list_supplies(self) -> list[Supply]:
        self._bills.clear()
        self._consumption_raw.clear()
        homes = await self._get("/profile/home-contexts")
        opp_codes: dict[str, str] = {}
        try:
            profile = await self._get("/profile/details")
            for sub in profile.get("subscriptions", []) or []:
                if sub.get("id") and sub.get("code"):
                    opp_codes[sub["id"]] = sub["code"]
        except ProviderError:
            _LOGGER.warning("NeN: profile details unavailable, unit prices will be missing")

        supplies: list[Supply] = []
        counts: dict[Utility, int] = {}
        for home in homes or []:
            for sub in home.get("subscriptions", []) or []:
                utility = _UTILITY.get(sub.get("utility"))
                if utility is None or not sub.get("id"):
                    continue
                counts[utility] = counts.get(utility, 0) + 1
                n = counts[utility]
                label = f"NeN {_LABEL[utility]}" + (f" {n}" if n > 1 else "")
                supplies.append(
                    Supply(
                        key=sub["id"],
                        utility=utility,
                        status=SupplyStatus.ACTIVE if sub.get("status") == "ACTIVE" else SupplyStatus.CLOSED,
                        provider=self.KEY,
                        label=label,
                        index=n,
                        private_ref={
                            "supply_id": sub.get("supplyId"),
                            "home_id": home.get("id"),
                            "opp_code": opp_codes.get(sub["id"]),
                            "offer_name": (sub.get("contractInformation") or {}).get("name"),
                        },
                    )
                )
        return supplies

    async def async_fetch_consumption(self, supply: Supply) -> Consumption:
        unit = _UNIT[supply.utility]
        supply_id = supply.private_ref.get("supply_id")
        if not supply_id:
            raise ProviderError("supply without supplyId")
        raw = await self._get(
            "/consumptions/b2c/global-consumptions",
            raw_auth=True,
            params={"supplyId": supply_id, "origin": "web"},
        )
        self._consumption_raw[supply.key] = raw or {}
        consumptions = (raw or {}).get("consumptions") or {}

        for entry in reversed((consumptions.get("g2") or {}).get("data") or []):
            if entry.get("isMissing") or entry.get("isPartial"):
                continue
            value = parse_number(entry.get("value"))
            if value is not None:
                return Consumption(value, unit, entry.get("period"), Granularity.DAY)

        for month in reversed(consumptions.get("pastMonths") or []):
            value = parse_number(month.get("realConsumption"))
            estimated = value is None
            if estimated:
                value = parse_number(month.get("estimatedConsumption"))
            if value is not None:
                return Consumption(
                    value, unit, _month_period(month.get("period")), Granularity.MONTH,
                    estimated=estimated
                )

        return Consumption(None, unit, None, Granularity.MONTH)

    async def async_fetch_contract(self, supply: Supply) -> Contract:
        data = await self._get(
            f"/subscriptions/contract/{supply.key}", raw_auth=True, params={"origin": "Web"}
        )
        gross = parse_number(data.get("subscriptionPrice"))
        discount = parse_number(data.get("subscriptionDiscount")) or 0.0
        installment = None if gross is None else round(gross + discount, 2)

        unit_price = None
        opp_code = supply.private_ref.get("opp_code")
        if opp_code:
            try:
                detail = await self._get(
                    "/miaproxy-auth/users/subscription-detail",
                    params={"code": opp_code, "subscriptionId": supply.key},
                )
                version = (detail or {}).get("productVersion") or {}
                unit_price = parse_number(version.get("consumptionPrice") or version.get("price"))
            except ProviderError:
                _LOGGER.debug("NeN: unit price unavailable for %s", supply.label)

        annual = (self._consumption_raw.get(supply.key) or {}).get("annualConsumptions") or {}
        # NeN sends 0 when the offer has no annual cap (gas).
        annual_cap = parse_number(annual.get("maxConsumption")) or None
        return Contract(
            offer_name=supply.private_ref.get("offer_name"),
            unit_price=unit_price,
            fixed_fee_monthly=None,
            monthly_installment=installment,
            annual_cap=annual_cap,
            end_date=_parse_date(data.get("renewalDate")),
            unit=_UNIT[supply.utility],
        )

    async def async_fetch_bill(self, supply: Supply) -> Bill:
        home_id = supply.private_ref.get("home_id")
        if not home_id:
            raise ProviderError("supply without home")
        if home_id not in self._bills:
            data = await self._get(f"/bills/details/{home_id}", raw_auth=True)
            self._bills[home_id] = (data or {}).get("invoices") or []
        code = next(k for k, v in _UTILITY.items() if v is supply.utility)
        invoice = next((i for i in self._bills[home_id] if i.get("utility") == code), None)
        if invoice is None:
            return Bill(None, "EUR", None, None, BillStatus.UNKNOWN)
        return Bill(
            amount=parse_number(invoice.get("amount")),
            currency="EUR",
            issue_date=_parse_date(invoice.get("emissionDate")),
            due_date=_parse_date(invoice.get("chargeDate")),
            status=_BILL_STATUS.get(invoice.get("status"), BillStatus.UNKNOWN),
        )
