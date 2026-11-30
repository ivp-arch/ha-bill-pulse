"""Dimensione provider (customer area of area-clienti.dimensione.com): internet line.

The login needs a one-time code sent to the user, so it only happens in the
config flow (async_start_login / async_complete_login). What is stored is the
email, the two session cookies of that login and its time; never the password.
The portal session ends after 2 hours without requests: the hourly poll keeps
it alive, and when it is refused Home Assistant asks for a new login.

One /dashboard read per update carries both the services and the invoices.
Only the fields listed here are read: the pages also hold personal data
(holder, tax code, address, IP, PPPoE and router passwords, IBAN...).
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.util import dt as dt_util

from ..models import Bill, BillStatus, Consumption, Contract, NextBill, Supply, SupplyStatus, Utility
from .base import AuthField, BlockNotSupported, Provider, ProviderAuthError, ProviderError
from .dimensione_api import DimensioneClient
from .nen import parse_number

_LOGGER = logging.getLogger(__name__)

_LINE_TYPE = "fisso"
_INVOICE_TYPE = "fattura"
_MONTHLY = "1"
# Line states other than "open" whose value may be logged (anything else is
# logged as "unknown state", since its text is not known to be harmless).
_KNOWN_STATES = {"closed", "suspended", "cancelled", "terminated"}


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _id(value: Any) -> str | None:
    """A provider id: only a plain string or integer (bool, float, list, dict... are not ids)."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return _text(value)


def _number(value: Any) -> float | None:
    number = parse_number(value)
    return number if number is not None and math.isfinite(number) else None


def _iso_date(value: Any) -> date | None:
    """The date part of an ISO date or date-time."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _dmy_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _id_order(contract_id: str) -> tuple[int, str]:
    # Numeric ids sort as numbers.
    return (len(contract_id), contract_id)


def _lines(props: dict) -> list[tuple[str, dict]]:
    """(contract_id, service) of the fixed lines, ordered by contract_id."""
    services = props.get("services")
    if not isinstance(services, list):
        raise ProviderError("no service list")
    lines = []
    for service in services:
        if not isinstance(service, dict) or service.get("type") != _LINE_TYPE:
            continue
        contract_id = _id(service.get("contract_id"))
        if contract_id is None:
            _LOGGER.debug("Dimensione: fixed line without a usable id skipped")
            continue
        lines.append((contract_id, service))
    return sorted(lines, key=lambda line: _id_order(line[0]))


def _bill_status(invoice: dict) -> BillStatus:
    paid = invoice.get("is_paid")
    if paid is True:
        return BillStatus.PAID
    if paid is not False:
        return BillStatus.UNKNOWN
    # A payment on its way (pending, direct debit order) is not overdue.
    if invoice.get("payment_pending") is True or invoice.get("in_payment_order") is True:
        return BillStatus.UNPAID
    return BillStatus.OVERDUE if invoice.get("is_due") is True else BillStatus.UNPAID


def _next_bill(service: dict) -> NextBill | None:
    amount = _number(service.get("contract_total_next_invoice"))
    when = _dmy_date(service.get("recurring_next_date"))
    return None if amount is None and when is None else NextBill(amount, when)


class DimensioneProvider(Provider):
    KEY = "dimensione"
    NAME = "Dimensione"
    AUTH_FIELDS = (AuthField("email", False), AuthField("password", True))
    # The portal session ends after 2 hours idle: an hourly read keeps it alive.
    POLL_INTERVAL = timedelta(hours=1)
    OWN_SESSION = True
    OTP = True

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, Any]) -> None:
        super().__init__(session, dict(credentials))
        self._email = (credentials.get("email") or "").strip()
        signed_in_at = credentials.get("signed_in_at")
        self._signed_in_at = signed_in_at if isinstance(signed_in_at, str) else None
        self._client = DimensioneClient(session, credentials.get("session_cookies"))
        # Props of the last /dashboard read: refreshed by every async_list_supplies
        # (once per update), reused by the contract and bill blocks of that update.
        self._props: dict | None = None
        self._codes_logged = False
        self._lines_logged = False

    def stored_credentials(self) -> dict[str, Any]:
        return {
            "email": self._email,
            "session_cookies": self._client.stored_cookies(),
            "signed_in_at": self._signed_in_at,
        }

    # --- login ----------------------------------------------------------------------

    async def async_start_login(self) -> None:
        password = self._credentials.get("password")
        if not password:
            raise ProviderAuthError("password needed")
        self._props = None
        await self._client.start_login(self._email, password)

    async def async_complete_login(self, code: str) -> str:
        await self._client.complete_login(code)
        self._signed_in_at = dt_util.utcnow().isoformat(timespec="seconds")
        # Drops the password: from now on only the session cookies are used.
        self._credentials = self.stored_credentials()
        return await self.async_validate()

    # --- reading --------------------------------------------------------------------

    def _log_session_age(self) -> None:
        try:
            signed_in = datetime.fromisoformat(self._signed_in_at or "")
        except ValueError:
            _LOGGER.debug("Dimensione: session refused, age unknown")
            return
        if signed_in.tzinfo is None:
            _LOGGER.debug("Dimensione: session refused, age unknown")
            return
        days = (dt_util.utcnow() - signed_in).total_seconds() / 86400
        _LOGGER.debug("Dimensione: session refused after %.1f days", days)

    async def _dashboard(self) -> dict:
        if not self._client.stored_cookies():
            raise ProviderAuthError("no session")
        try:
            props = await self._client.page("/dashboard")
        except ProviderAuthError:
            self._log_session_age()
            raise
        codes = props.get("ts_codes")
        if isinstance(codes, list) and len(codes) > 1 and not self._codes_logged:
            # Only the count: the entries hold the holder's name and tax code.
            _LOGGER.debug("Dimensione: %d customer codes on this login, only the selected one is read", len(codes))
            self._codes_logged = True
        self._props = props
        return props

    async def _line(self, supply: Supply) -> tuple[bool, dict, dict]:
        """(first line of the account, service, props) for a supply."""
        props = self._props if self._props is not None else await self._dashboard()
        lines = _lines(props)
        wanted = supply.private_ref.get("contract_id")
        for index, (contract_id, service) in enumerate(lines):
            if contract_id == wanted:
                return index == 0, service, props
        raise ProviderError("line not found")

    # --- interface ------------------------------------------------------------------

    async def async_validate(self) -> str:
        """The selected customer code: only for the entry unique_id, never logged or stored."""
        code = (await self._dashboard()).get("selected_ts_code")
        account = _text(code) if isinstance(code, (str, int)) else None
        if account is None:
            raise ProviderError("no customer code")
        return account

    async def async_list_supplies(self) -> list[Supply]:
        lines = _lines(await self._dashboard())
        if len(lines) > 1 and not self._lines_logged:
            _LOGGER.debug("Dimensione: %d internet lines, invoices go to the first", len(lines))
            self._lines_logged = True
        supplies = []
        for n, (contract_id, service) in enumerate(lines, start=1):
            state = service.get("state")
            if state != "open":
                # isinstance first: a list or dict state is not hashable.
                if isinstance(state, str) and state in _KNOWN_STATES:
                    _LOGGER.debug("Dimensione: line state %s treated as closed", state)
                else:
                    _LOGGER.debug("Dimensione: line in an unknown state treated as closed")
            supplies.append(
                Supply(
                    key=f"{Utility.INTERNET}-{contract_id}",
                    utility=Utility.INTERNET,
                    status=SupplyStatus.ACTIVE if state == "open" else SupplyStatus.CLOSED,
                    provider=self.KEY,
                    label="Dimensione Internet" + (f" {n}" if n > 1 else ""),
                    index=n,
                    private_ref={"contract_id": contract_id, "order_id": _id(service.get("order_id"))},
                )
            )
        return supplies

    async def async_fetch_consumption(self, supply: Supply) -> Consumption:
        raise BlockNotSupported

    async def async_fetch_contract(self, supply: Supply) -> Contract:
        _, service, _ = await self._line(supply)
        fee = None
        period = _text(service.get("billing_period"))
        if period == _MONTHLY:
            fee = _number(service.get("monthly_price"))
        else:
            # No conversion: we estimate nothing.
            shown = period if period is not None and period.isdigit() and len(period) <= 2 else "unrecognised"
            _LOGGER.debug("Dimensione: billing period %s is not monthly, no monthly fee", shown)
        return Contract(
            offer_name=_text(service.get("name")),
            unit_price=None,
            fixed_fee_monthly=fee,
            monthly_installment=None,
            annual_cap=None,
            end_date=None,
        )

    async def async_fetch_bill(self, supply: Supply) -> Bill:
        first, service, props = await self._line(supply)
        upcoming = _next_bill(service)
        latest: tuple[date, dict] | None = None
        # Invoices are account-level, with no link to a line: they go to the first.
        data = props.get("invoices_data") if first else None
        invoices = data.get("invoices") if isinstance(data, dict) else None
        for invoice in invoices if isinstance(invoices, list) else []:
            if not isinstance(invoice, dict) or invoice.get("type") != _INVOICE_TYPE:
                continue
            issued = _iso_date(invoice.get("date"))
            # Strictly later: on the same date the first invoice in list order is kept.
            if issued is not None and (latest is None or issued > latest[0]):
                latest = (issued, invoice)
        if latest is None:
            return Bill(None, "EUR", None, None, BillStatus.UNKNOWN, next=upcoming)
        issued, invoice = latest
        return Bill(
            _number(invoice.get("amount")),
            "EUR",
            issued,
            _iso_date(invoice.get("due_date")),
            _bill_status(invoice),
            next=upcoming,
        )
