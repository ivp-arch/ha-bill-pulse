"""NeN (nen.it) provider.

Login, endpoints and response shapes adapted from nen-hacs-component
(https://github.com/abonforti/nen-hacs-component, MIT License, see NOTICE).
NeN's API is unofficial and undocumented: it may change without notice.

Only a Cognito refresh token is stored: the password is used once, for the
first login, and then dropped. When the refresh token is refused, Home
Assistant asks for the password again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.util import dt as dt_util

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


def _make_cognito(username: str, refresh_token: str | None = None):
    """Create the Cognito client (replaced in tests)."""
    from pycognito import Cognito

    return Cognito(COGNITO_USER_POOL_ID, COGNITO_CLIENT_ID, username=username, refresh_token=refresh_token)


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
        super().__init__(session, dict(credentials))
        self._username = credentials.get("username", "").strip()
        self._refresh_token: str | None = credentials.get("refresh_token") or None
        signed_in_at = credentials.get("signed_in_at")
        self._signed_in_at = signed_in_at if isinstance(signed_in_at, str) else None
        self._token: str | None = None
        self._token_expiry = 0.0
        # Never log in or renew twice in parallel (blocks are fetched concurrently).
        self._auth_lock = asyncio.Lock()
        # Per-update caches, reset by async_list_supplies.
        self._bills: dict[str, list[dict]] = {}
        self._consumption_raw: dict[str, dict] = {}

    def stored_credentials(self) -> dict[str, str]:
        stored = {"username": self._username}
        if self._refresh_token:
            stored["refresh_token"] = self._refresh_token
        if self._signed_in_at:
            stored["signed_in_at"] = self._signed_in_at
        return stored

    # --- auth -------------------------------------------------------------

    def _auth_sync(self, password: str | None) -> Any:
        """Log in with the password, or renew with the refresh token (blocking)."""
        from botocore.exceptions import ClientError

        cognito = _make_cognito(self._username, None if password else self._refresh_token)
        try:
            if password:
                cognito.authenticate(password=password)
            else:
                cognito.renew_access_token()
        except ClientError as err:
            code = err.response.get("Error", {}).get("Code", "")
            if code in _CREDENTIAL_ERRORS:
                if not password:
                    self._log_refresh_age()
                raise ProviderAuthError(f"credentials rejected ({code})") from err
            raise ProviderError(f"authentication failed ({code})") from err
        if not cognito.id_token:
            raise ProviderError("authentication returned no token")
        if password and not cognito.refresh_token:
            raise ProviderError("authentication returned no refresh token")
        return cognito

    def _token_age(self) -> float | None:
        """Days since the password login, or None when unknown."""
        try:
            signed_in = datetime.fromisoformat(self._signed_in_at or "")
        except ValueError:
            return None
        if signed_in.tzinfo is None:
            return None
        return (dt_util.utcnow() - signed_in).total_seconds() / 86400

    def _log_refresh_age(self) -> None:
        days = self._token_age()
        if days is None:
            _LOGGER.debug("NeN: refresh token refused, age unknown")
        else:
            _LOGGER.debug("NeN: refresh token refused after %.1f days", days)

    async def _obtain_token(self) -> str:
        password = self._credentials.get("password") or None
        if not password and not self._refresh_token:
            _LOGGER.warning("NeN: no refresh token or password stored, sign in again")
            raise ProviderAuthError("no refresh token or password")
        loop = asyncio.get_running_loop()
        try:
            cognito = await loop.run_in_executor(None, self._auth_sync, password)
        except ProviderError:
            raise
        except Exception as err:  # noqa: BLE001 - network or AWS failure
            raise ProviderError(f"authentication unavailable: {type(err).__name__}") from err

        if password:
            self._refresh_token = cognito.refresh_token
            self._signed_in_at = dt_util.utcnow().isoformat(timespec="seconds")
            # Drops the password: from now on only the refresh token is used.
            self._credentials = self.stored_credentials()
            changed = True
            _LOGGER.debug("NeN: signed in with the password, refresh token kept")
        else:
            changed = bool(cognito.refresh_token) and cognito.refresh_token != self._refresh_token
            if changed:
                self._refresh_token = cognito.refresh_token
                self._credentials = self.stored_credentials()
            days = self._token_age()
            _LOGGER.debug(
                "NeN: token renewed (refresh token changed: %s, refresh token age %s)",
                "yes" if changed else "no",
                "unknown" if days is None else f"{days:.1f} days",
            )
        if changed and self.on_credentials_update is not None:
            self.on_credentials_update(self.stored_credentials())
        return cognito.id_token

    async def _ensure_token(self) -> str:
        async with self._auth_lock:
            if not (self._token and time.monotonic() < self._token_expiry):
                self._token = await self._obtain_token()
                self._token_expiry = time.monotonic() + _TOKEN_LIFETIME
            return self._token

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
        except ProviderAuthError:
            raise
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
