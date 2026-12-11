"""Octopus Energy Italy provider (Kraken GraphQL API).

Endpoint, token mutations and query fields adapted from
HomeAssistant-OctopusEnergyIT
(https://github.com/samuelebistoletti/HomeAssistant-OctopusEnergyIT, MIT
License, see NOTICE) and checked against probes of a real account. Error codes
from https://developer.oeit-kraken.energy/ (see _TRANSIENT_ERRORS and
_is_token_error).

Only the refresh token is stored: the password is used once, for the first
login, and then dropped. The refresh token rotates and is handed back to the
integration through on_credentials_update.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from homeassistant.util import dt as dt_util

from ..models import (
    Bill,
    BillStatus,
    Consumption,
    Contract,
    Granularity,
    Reading,
    Supply,
    SupplyStatus,
    Utility,
)
from .base import AuthField, Provider, ProviderAuthError, ProviderError
from .nen import parse_number

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.oeit-kraken.energy/v1/graphql/"

LOGIN_MUTATION = """
mutation krakenTokenAuthentication($email: String!, $password: String!) {
  obtainKrakenToken(input: { email: $email, password: $password }) {
    token
    refreshToken
    refreshExpiresIn
  }
}
"""

REFRESH_TOKEN_MUTATION = """
mutation krakenTokenRefresh($refreshToken: String!) {
  obtainKrakenToken(input: { refreshToken: $refreshToken }) {
    token
    refreshToken
    refreshExpiresIn
  }
}
"""

ACCOUNTS_QUERY = """
query BillPulseAccounts {
  viewer {
    accounts {
      number
      ledgers {
        number
        ledgerType
      }
    }
  }
}
"""

# Kept small on purpose: a composite query with products, agreements and bills
# made the real API answer KT-CT-7899 (internal error).
SUPPLY_POINTS_QUERY = """
query BillPulseSupplyPoints($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    properties {
      id
      electricitySupplyPoints {
        id
        pod
        status
      }
      gasSupplyPoints {
        id
        pdr
        status
      }
    }
  }
}
"""

# Cumulative meter readings: the consumption is the difference of the last two.
ELECTRICITY_MEASUREMENTS_QUERY = """
query BillPulseElectricityMeasurements($propertyId: ID!, $pod: String!, $startOn: Date, $first: Int, $last: Int) {
  property(id: $propertyId) {
    measurements(
      startOn: $startOn
      first: $first
      last: $last
      utilityFilters: [
        {
          electricityFilters: {
            marketSupplyPointId: $pod
            readingFrequencyType: POINT_IN_TIME
            readingDirection: CONSUMPTION
          }
        }
      ]
    ) {
      edges {
        node {
          value
          unit
          readAt
        }
      }
    }
  }
}
"""

GAS_READINGS_QUERY = """
query BillPulseGasReadings($accountNumber: String!, $pdr: String!, $dateFrom: Date, $first: Int) {
  gasMeterReadings(accountNumber: $accountNumber, pdr: $pdr, dateFrom: $dateFrom, first: $first) {
    edges {
      node {
        readingDate
        readingType
        consumptionValue
      }
    }
  }
}
"""

_PRODUCT_FIELDS = """
        __typename
        ... on {type} {
          displayName
          params {
            productType
            consumptionCharge
            annualStandingCharge
          }
          prices {
            consumptionCharge
            annualStandingCharge
          }
        }"""


def _contract_query(name: str, points_field: str, product_type: str) -> str:
    product = _PRODUCT_FIELDS.replace("{type}", product_type)
    return f"""
query BillPulse{name}Contract($accountNumber: String!) {{
  account(accountNumber: $accountNumber) {{
    properties {{
      {points_field} {{
        id
        product {{{product}
        }}
        agreements(first: 10) {{
          edges {{
            node {{
              validFrom
              validTo
              isActive
              product {{{product}
              }}
            }}
          }}
        }}
      }}
    }}
  }}
}}
"""


ELECTRICITY_CONTRACT_QUERY = _contract_query("Electricity", "electricitySupplyPoints", "ElectricityProductType")
GAS_CONTRACT_QUERY = _contract_query("Gas", "gasSupplyPoints", "GasProductType")

# The minimal bill query that worked on the real API: a richer one (totals,
# other document types) answered data: null.
BILL_QUERY = """
query BillPulseBill($accountNumber: String!, $ledgerNumber: String!) {
  account(accountNumber: $accountNumber) {
    bills(first: 1, ledgerNumber: $ledgerNumber) {
      edges {
        node {
          __typename
          issuedDate
          fromDate
          toDate
          ... on PeriodBasedDocumentType {
            documentDebtPosition {
              dueDate
              expectedAmount
              remainingAmount
            }
          }
        }
      }
    }
  }
}
"""

# Totals of the last bill, in a query of their own: on the real API (2026-12-11)
# the debt position's expectedAmount also held the balance still open when the
# bill was issued, so the bill amount is its gross charges minus its gross
# credits. A query with the totals failed for a closed electricity ledger
# (KT-CT-7899): kept apart so the bill's dates and status survive.
BILL_TOTALS_QUERY = """
query BillPulseBillTotals($accountNumber: String!, $ledgerNumber: String!) {
  account(accountNumber: $accountNumber) {
    bills(first: 1, ledgerNumber: $ledgerNumber) {
      edges {
        node {
          issuedDate
          ... on PeriodBasedDocumentType {
            totalCharges { grossTotal }
            totalCredits { grossTotal }
          }
        }
      }
    }
  }
}
"""

# Errors that say nothing about the credentials: KT-CT-7899 "An internal error
# occurred." and KT-CT-1113 "Disabled GraphQL field requested." (both listed
# for obtainKrakenToken), KT-CT-1199 (rate limited, API basics guide) and errors
# without a code. Any other obtainKrakenToken error rejects the credentials or
# the refresh token: documented KT-CT-1134 "The refresh token has expired.",
# KT-CT-1135 "Please make sure the refresh token is correct."; wrong passwords
# answer KT-CT-1138 according to the reference integration.
_TRANSIENT_ERRORS = frozenset({"KT-CT-7899", "KT-CT-1113", "KT-CT-1199"})
# Expired access token on a query: KT-CT-1124 (reference integration; the
# Italian docs do not list it). AUTHORIZATION-type errors (KT-CT-1111 and
# siblings: "Check authentication or roles/permissions.") get the same single
# retry.
_TOKEN_EXPIRED_ERRORS = frozenset({"KT-CT-1124"})

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_TOKEN_LIFETIME = 55 * 60  # access tokens last 60 minutes; renew a bit earlier.
_LABEL = {Utility.ELECTRICITY: "Electricity", Utility.GAS: "Gas"}
_LEDGER = {Utility.ELECTRICITY: "ITA_ELECTRICITY_LEDGER", Utility.GAS: "ITA_GAS_LEDGER"}
_CONTRACT_UNIT = {Utility.ELECTRICITY: "kWh", Utility.GAS: "Smc"}
_CONTRACT_QUERY = {Utility.ELECTRICITY: ELECTRICITY_CONTRACT_QUERY, Utility.GAS: GAS_CONTRACT_QUERY}
# Octopus contracts are Italian: their end dates are read in Rome time,
# whatever time zone Home Assistant uses.
_ROME = ZoneInfo("Europe/Rome")
_READINGS_DAYS = 400
# History: one request per call. Gas readings are about monthly (13 cover the
# 400 days, newest first); electricity measurements are daily and are read
# oldest first, one page from the window start, which `after` moves forward.
_GAS_HISTORY_READINGS = 13
_ELECTRICITY_HISTORY_PAGE = 100
# (utility, list field, code field) in a property.
_POINTS = (
    (Utility.ELECTRICITY, "electricitySupplyPoints", "pod"),
    (Utility.GAS, "gasSupplyPoints", "pdr"),
)


def _code(error: Any) -> str | None:
    if not isinstance(error, dict):
        return None
    return (error.get("extensions") or {}).get("errorCode")


def _is_token_error(error: Any) -> bool:
    if not isinstance(error, dict):
        return False
    extensions = error.get("extensions") or {}
    message = str(error.get("message") or "").lower()
    return (
        extensions.get("errorCode") in _TOKEN_EXPIRED_ERRORS
        # Broad on purpose: a permissions error also matches, but it only costs
        # one token renewal per poll (then ProviderError), never a reauth.
        or extensions.get("errorType") == "AUTHORIZATION"
        or ("expired" in message and ("token" in message or "jwt" in message))
    )


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _end_date(valid_to: Any) -> date | None:
    """Last day of a contract whose validTo is the (excluded) end instant."""
    end = _parse_datetime(valid_to)
    if end is None:
        return None
    local = end.astimezone(_ROME)
    if local.time() == datetime.min.time():
        return local.date() - timedelta(days=1)
    return local.date()


def _difference(earlier: Any, latest: Any) -> float | None:
    """Consumption between two cumulative readings; None if a meter was reset."""
    a, b = parse_number(earlier), parse_number(latest)
    if a is None or b is None or b < a:
        return None
    return round(b - a, 3)


def _interval(earlier: Any, latest: Any) -> float | None:
    """Like _difference, for history: also None for non-finite or negative readings."""
    a, b = parse_number(earlier), parse_number(latest)
    if a is None or b is None or not (math.isfinite(a) and math.isfinite(b)) or a < 0:
        return None
    return _difference(a, b)


def _grouped(points: list[tuple[datetime, Any, bool]]) -> list[tuple[datetime, Any, bool]]:
    """One point per start, in order: several readings at the same start count
    as one real reading only if all are real with the same value, otherwise as
    an estimate (both intervals around it are dropped). Points are sorted by start.
    """
    grouped: list[tuple[datetime, Any, bool]] = []
    i = 0
    while i < len(points):
        j = i
        while j < len(points) and points[j][0] == points[i][0]:
            j += 1
        group = points[i:j]
        values = {parse_number(value) for _, value, _ in group}
        real = all(actual for _, _, actual in group) and len(values) == 1 and None not in values
        grouped.append((points[i][0], group[0][1] if real else None, real))
        i = j
    return grouped


def _edges(connection: Any) -> list[dict]:
    edges = (connection or {}).get("edges") or []
    return [e["node"] for e in edges if isinstance(e, dict) and isinstance(e.get("node"), dict)]


_CODE_FORMAT = re.compile(r"KT-[A-Z]+-\d+")


def _codes(errors: list) -> str:
    """Kraken error codes only (safe to log): never messages, which may hold ids."""
    codes = {c if _CODE_FORMAT.fullmatch(c) else "other" for c in map(_code, errors) if isinstance(c, str)}
    return ",".join(sorted(codes)) or "no code"


def _days_left(expires_at: Any) -> str:
    """Days until a Unix timestamp, for logs ("unknown" when absent)."""
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return "unknown"
    return f"{(expires_at - dt_util.utcnow().timestamp()) / 86400:.1f} days"


class OctopusProvider(Provider):
    KEY = "octopus"
    NAME = "Octopus Energy"
    AUTH_FIELDS = (AuthField("email", False), AuthField("password", True))
    POLL_INTERVAL = timedelta(hours=6)

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, str]) -> None:
        super().__init__(session, dict(credentials))
        self._email = credentials.get("email", "").strip()
        self._token: str | None = None
        self._token_expiry = 0.0
        # A rotated refresh token works once: never renew twice in parallel.
        self._auth_lock = asyncio.Lock()

    def stored_credentials(self) -> dict[str, str]:
        stored = {"email": self._email}
        if self._credentials.get("refresh_token"):
            stored["refresh_token"] = self._credentials["refresh_token"]
        return stored

    # --- transport ---------------------------------------------------------

    async def _post(self, query: str, variables: dict, token: str | None) -> dict:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token  # raw JWT, no "Bearer"
        body = {"query": query, "variables": variables}
        try:
            async with self._session.post(API_URL, json=body, headers=headers, timeout=_TIMEOUT) as resp:
                if resp.status >= 500:
                    raise ProviderError(f"HTTP {resp.status}")
                try:
                    payload = await resp.json(content_type=None)
                except ValueError as err:
                    raise ProviderError(f"invalid response (HTTP {resp.status})") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProviderError(f"request failed: {type(err).__name__}") from err
        # GraphQL answers 200; a 4xx is accepted only with a GraphQL error body.
        if not isinstance(payload, dict) or (resp.status != 200 and not payload.get("errors")):
            raise ProviderError(f"unexpected response (HTTP {resp.status})")
        return payload

    # --- auth ----------------------------------------------------------------

    async def _obtain_token(self) -> None:
        refresh_token = self._credentials.get("refresh_token")
        if refresh_token:
            query, variables = REFRESH_TOKEN_MUTATION, {"refreshToken": refresh_token}
        elif self._credentials.get("password"):
            query = LOGIN_MUTATION
            variables = {"email": self._email, "password": self._credentials["password"]}
        else:
            _LOGGER.warning("Octopus: no refresh token or password stored, sign in again")
            raise ProviderAuthError("no refresh token or password")

        payload = await self._post(query, variables, None)
        if errors := payload.get("errors"):
            codes = _codes(errors)
            if any(_code(e) is None or _code(e) in _TRANSIENT_ERRORS for e in errors):
                _LOGGER.debug("Octopus: token request failed (%s)", codes)
                raise ProviderError(f"token request failed ({codes})")
            _LOGGER.warning("Octopus: sign-in rejected (%s), reauthentication needed", codes)
            raise ProviderAuthError(f"token request rejected ({codes})")
        result = (payload.get("data") or {}).get("obtainKrakenToken") or {}
        token = result.get("token")
        new_refresh = result.get("refreshToken") or refresh_token
        if not isinstance(token, str) or not token or not isinstance(new_refresh, str):
            raise ProviderError("token response without token")

        self._token = token
        self._token_expiry = time.monotonic() + _TOKEN_LIFETIME
        # Drops the password: from now on only the refresh token is used.
        self._credentials = {"email": self._email, "refresh_token": new_refresh}
        _LOGGER.debug(
            "Octopus: token obtained (refresh token changed: %s, refresh token expires in %s)",
            "yes" if new_refresh != refresh_token else "no",
            _days_left(result.get("refreshExpiresIn")),
        )
        if new_refresh != refresh_token and self.on_credentials_update is not None:
            self.on_credentials_update(self.stored_credentials())

    async def _ensure_token(self) -> str:
        async with self._auth_lock:
            if not (self._token and time.monotonic() < self._token_expiry):
                await self._obtain_token()
            return self._token

    async def _query(self, query: str, variables: dict | None = None) -> dict:
        for attempt in (1, 2):
            token = await self._ensure_token()
            payload = await self._post(query, variables or {}, token)
            if errors := payload.get("errors"):
                if attempt == 1 and any(_is_token_error(e) for e in errors):
                    _LOGGER.debug("Octopus: token error on a query (%s), renewing once", _codes(errors))
                    # Expired: renew once with the refresh token and repeat.
                    if self._token == token:
                        self._token = None
                    continue
                _LOGGER.debug("Octopus: query failed (%s)", _codes(errors))
                raise ProviderError(f"query failed ({_codes(errors)})")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ProviderError("empty response")
            return data
        raise ProviderError("token rejected after renewal")

    async def _accounts(self) -> list[dict]:
        data = await self._query(ACCOUNTS_QUERY)
        accounts = [
            a for a in ((data.get("viewer") or {}).get("accounts") or [])
            if isinstance(a, dict) and a.get("number")
        ]
        if not accounts:
            raise ProviderError("no account")
        return accounts

    # --- interface -------------------------------------------------------------

    async def async_validate(self) -> str:
        return (await self._accounts())[0]["number"].lower()

    async def async_list_supplies(self) -> list[Supply]:
        supplies: list[Supply] = []
        counts: dict[Utility, int] = {}
        for account in await self._accounts():
            number = account["number"]
            ledgers = {
                l.get("ledgerType"): l.get("number")
                for l in account.get("ledgers") or [] if isinstance(l, dict)
            }
            data = await self._query(SUPPLY_POINTS_QUERY, {"accountNumber": number})
            for prop in (data.get("account") or {}).get("properties") or []:
                for utility, field, code_key in _POINTS:
                    for point in prop.get(field) or []:
                        if not point.get("id"):
                            continue
                        status = point.get("status")
                        if status != "ON_SUPPLY":
                            _LOGGER.debug("Octopus: supply status %s treated as closed", status)
                        counts[utility] = counts.get(utility, 0) + 1
                        n = counts[utility]
                        supplies.append(
                            Supply(
                                # Electricity and gas points are separate
                                # collections: their ids may coincide.
                                key=f"{utility}-{point['id']}",
                                utility=utility,
                                status=SupplyStatus.ACTIVE if status == "ON_SUPPLY" else SupplyStatus.CLOSED,
                                provider=self.KEY,
                                label=f"Octopus {_LABEL[utility]}" + (f" {n}" if n > 1 else ""),
                                index=n,
                                private_ref={
                                    "account_number": number,
                                    "property_id": prop.get("id"),
                                    "point_id": str(point["id"]),
                                    code_key: point.get(code_key),
                                    "ledger_number": ledgers.get(_LEDGER[utility]),
                                },
                            )
                        )
        return supplies

    async def async_fetch_consumption(self, supply: Supply) -> Consumption:
        ref = supply.private_ref
        since = (dt_util.now().date() - timedelta(days=_READINGS_DAYS)).isoformat()
        if supply.utility is Utility.ELECTRICITY:
            data = await self._query(
                ELECTRICITY_MEASUREMENTS_QUERY,
                {"propertyId": ref.get("property_id"), "pod": ref.get("pod"), "startOn": since, "last": 2},
            )
            readings = sorted(
                (
                    (at, n) for n in _edges((data.get("property") or {}).get("measurements"))
                    if (at := _parse_datetime(n.get("readAt"))) is not None
                ),
                key=lambda reading: reading[0],
            )
            value = None
            if len(readings) >= 2:
                value = _difference(readings[-2][1].get("value"), readings[-1][1].get("value"))
            if value is not None:
                # The earlier reading is taken at midnight (Rome) opening the measured day.
                period = readings[-2][0].astimezone(_ROME).date().isoformat()
                return Consumption(value, "kWh", period, Granularity.DAY)
            return Consumption(None, "kWh", None, Granularity.DAY)

        # Gas readings come newest first (probe; the reference integration asks
        # `first` and takes readings[0] as the latest), so `first`, not `last`.
        data = await self._query(
            GAS_READINGS_QUERY,
            {"accountNumber": ref.get("account_number"), "pdr": ref.get("pdr"), "dateFrom": since, "first": 2},
        )
        nodes = _edges(data.get("gasMeterReadings"))
        nodes = sorted((n for n in nodes if _parse_date(n.get("readingDate"))), key=lambda n: n["readingDate"])
        if len(nodes) >= 2:
            earlier, latest = nodes[-2], nodes[-1]
            value = _difference(earlier.get("consumptionValue"), latest.get("consumptionValue"))
            if value is not None:
                return Consumption(
                    value, "m³", latest["readingDate"][:7], Granularity.MONTH,
                    estimated=any(n.get("readingType") != "ACTUAL" for n in (earlier, latest)),
                )
        return Consumption(None, "m³", None, Granularity.MONTH)

    def _history_since(self, after: datetime | None) -> str:
        """First date to ask: the readings window, narrowed to the day before `after`.

        The day before, whether the API bound is inclusive or not, so the
        reading opening the first interval after `after` is always returned.
        """
        since = dt_util.now().date() - timedelta(days=_READINGS_DAYS)
        if after is not None:
            since = max(since, after.astimezone(_ROME).date() - timedelta(days=1))
        return since.isoformat()

    async def async_fetch_history(self, supply: Supply, after: datetime | None) -> list[Reading]:
        """Consumption between consecutive cumulative readings, oldest first.

        One Reading per interval at the hour of its earlier reading. Gas readings
        are dates (taken during that day, usually the last of the month), so a
        gas interval starts at local midnight of the day after the earlier
        reading: the 1st of the consumed month. An interval touching an estimated, dirty
        or reset reading is dropped: the importer only appends, so it stays a
        gap rather than being replaced later by a different interval.

        Limit: a replaced meter shows only as a reading lower than the previous
        one (the readings do not say which meter they come from), so the
        consumption between the last reading of the old meter and the first of
        the new one is lost; a new meter reading higher than the old one would
        not be noticed at all.
        """
        ref = supply.private_ref
        since = self._history_since(after)
        if supply.utility is Utility.ELECTRICITY:
            data = await self._query(
                ELECTRICITY_MEASUREMENTS_QUERY,
                {"propertyId": ref.get("property_id"), "pod": ref.get("pod"), "startOn": since,
                 "first": _ELECTRICITY_HISTORY_PAGE},
            )
            points = sorted(
                (
                    (at.astimezone(UTC).replace(minute=0, second=0, microsecond=0), n.get("value"), True)
                    for n in _edges((data.get("property") or {}).get("measurements"))
                    if (at := _parse_datetime(n.get("readAt"))) is not None
                ),
                key=lambda point: point[0],
            )
            granularity = Granularity.DAY
        else:
            data = await self._query(
                GAS_READINGS_QUERY,
                {"accountNumber": ref.get("account_number"), "pdr": ref.get("pdr"), "dateFrom": since,
                 "first": _GAS_HISTORY_READINGS},
            )
            nodes = _edges(data.get("gasMeterReadings"))
            if len(nodes) == _GAS_HISTORY_READINGS:
                _LOGGER.debug(
                    "Octopus: gas history answer is full (%d readings), older readings not asked", len(nodes)
                )
            points = sorted(
                (
                    (datetime.combine(day + timedelta(days=1), datetime.min.time(), _ROME),
                     n.get("consumptionValue"),
                     n.get("readingType") == "ACTUAL")
                    for n in nodes
                    if (day := _parse_date(n.get("readingDate"))) is not None
                ),
                key=lambda point: point[0],
            )
            granularity = Granularity.MONTH

        points = _grouped(points)
        readings: list[Reading] = []
        for (start, earlier, real_earlier), (_, latest, real_latest) in zip(points, points[1:]):
            if not (real_earlier and real_latest) or (after is not None and start <= after):
                continue
            value = _interval(earlier, latest)
            if value is not None:
                readings.append(Reading(start, value, granularity))
        return readings

    async def async_fetch_contract(self, supply: Supply) -> Contract:
        ref = supply.private_ref
        field = next(f for u, f, _ in _POINTS if u is supply.utility)
        data = await self._query(_CONTRACT_QUERY[supply.utility], {"accountNumber": ref.get("account_number")})
        point = next(
            (
                p
                for prop in (data.get("account") or {}).get("properties") or []
                for p in prop.get(field) or []
                if str(p.get("id")) == str(ref.get("point_id"))
            ),
            None,
        )
        if point is None:
            raise ProviderError("supply point not found")

        agreements = _edges(point.get("agreements"))
        agreement = next((a for a in agreements if a.get("isActive") is True), None)
        if agreement is None:
            now = dt_util.now()
            started = [
                (start, a) for a in agreements
                if (start := _parse_datetime(a.get("validFrom"))) is not None and start <= now
            ]
            agreement = max(started, key=lambda item: item[0])[1] if started else None
        # The offer may come from the point's current product while end_date
        # always comes from the selected agreement.
        product = point.get("product") or (agreement or {}).get("product") or {}
        params = product.get("params") or {}
        prices = product.get("prices") or {}

        product_type = params.get("productType")
        price_type = unit_price = price_spread = None
        if isinstance(product_type, str) and product_type.startswith("FIXED"):
            price_type, unit_price = "fixed", parse_number(prices.get("consumptionCharge"))
        elif product_type == "VARIABLE":
            # params carries the spread over the index ("0,06"), prices nothing usable.
            price_type, price_spread = "variable", parse_number(params.get("consumptionCharge"))
        annual_fee = parse_number(prices.get("annualStandingCharge"))
        if annual_fee is None:
            annual_fee = parse_number(params.get("annualStandingCharge"))
        return Contract(
            offer_name=product.get("displayName"),
            unit_price=unit_price,
            fixed_fee_monthly=None if annual_fee is None else round(annual_fee / 12, 2),
            monthly_installment=None,
            annual_cap=None,
            end_date=_end_date((agreement or {}).get("validTo")),
            unit=_CONTRACT_UNIT[supply.utility],
            price_type=price_type,
            price_spread=price_spread,
        )

    async def _bill_amount(self, ref: dict, issued: date | None) -> float | None:
        """Gross charges minus gross credits of the last bill, in EUR; None when unknown."""
        try:
            data = await self._query(
                BILL_TOTALS_QUERY, {"accountNumber": ref.get("account_number"), "ledgerNumber": ref["ledger_number"]}
            )
        except ProviderAuthError:
            raise
        except ProviderError:
            _LOGGER.debug("Octopus: bill totals not available")
            return None
        nodes = _edges((data.get("account") or {}).get("bills"))
        node = nodes[0] if nodes else {}
        if issued is None or _parse_date(node.get("issuedDate")) != issued:
            return None
        charges = parse_number((node.get("totalCharges") or {}).get("grossTotal"))
        credits = parse_number((node.get("totalCredits") or {}).get("grossTotal"))
        if charges is None or credits is None or node.get("totalCredits") is None:
            return None
        return round((charges - credits) / 100, 2)  # cents

    async def async_fetch_bill(self, supply: Supply) -> Bill:
        ref = supply.private_ref
        if not ref.get("ledger_number"):
            raise ProviderError("supply without ledger")
        data = await self._query(
            BILL_QUERY, {"accountNumber": ref.get("account_number"), "ledgerNumber": ref["ledger_number"]}
        )
        nodes = _edges((data.get("account") or {}).get("bills"))
        if not nodes:
            return Bill(None, "EUR", None, None, BillStatus.UNKNOWN)
        node = nodes[0]
        position = node.get("documentDebtPosition")
        period_based = node.get("__typename") == "PeriodBasedDocumentType"
        if not period_based or not isinstance(position, dict):
            position = None
        position = position or {}
        remaining = parse_number(position.get("remainingAmount"))
        due = _parse_date(position.get("dueDate"))
        if remaining == 0:
            status = BillStatus.PAID
        elif remaining is not None and remaining > 0:
            overdue = due is not None and due < dt_util.now().date()
            status = BillStatus.OVERDUE if overdue else BillStatus.UNPAID
        else:  # no position, or a credit (negative remainder): not a bill state we know
            status = BillStatus.UNKNOWN
        issued = _parse_date(node.get("issuedDate"))
        return Bill(
            amount=await self._bill_amount(ref, issued) if period_based else None,
            currency="EUR",
            issue_date=issued,
            due_date=due,
            status=status,
        )
