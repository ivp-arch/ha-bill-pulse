# Bill Pulse — attribute contract

`contract_version: 1`. This is the only interface between the integration and
`bill-pulse-card`. The card reads these attributes and computes nothing.

Bump `contract_version` only for breaking changes (rename, removal, change of
meaning). New attributes or new enum values are additive and keep the version.

## Summary sensor (one per supply)

State: `ok` | `partial` | `unavailable` | `auth_required` | `closed`.

- `closed`: the provider reports the supply as closed (wins over block states).
- `auth_required`: the provider rejected the stored credentials; Home Assistant
  shows a reauthentication notice. Last known data stay in the attributes.
- `ok`: every supported block (see `blocks`) was fetched in the last update.
- `unavailable`: no supported block was fetched.
- `partial`: some supported blocks were fetched, some failed.

| Attribute | Type | Notes |
|---|---|---|
| `contract_version` | int | `1` |
| `utility` | `"electricity"` \| `"gas"` \| `"internet"` | |
| `provider` | string | provider key, e.g. `"nen"` |
| `provider_name` | string | provider display name, e.g. `"NeN"` |
| `supply_index` | int ≥ 1 | 1 for the first supply of a utility on the account, 2 for the second... |
| `supply_label` | string | English, e.g. `"NeN Electricity"`; `" 2"`, `" 3"` suffix for more supplies of the same utility. The device name shown in HA is translated; the card localizes from `utility` |
| `supply_status` | `"active"` \| `"closed"` | |
| `consumption` | object \| null | see below; null when never fetched or unsupported |
| `consumption_to_date` | object \| null | the month in progress so far, see below; null when the provider does not give it |
| `contract` | object \| null | see below |
| `last_bill` | object \| null | see below |
| `next_bill` | object \| null | see below; null when the provider gives no forecast or the bill block has no data yet; on a bill block error it keeps the last success |
| `blocks` | object | `{consumption, contract, bill}`, each `{status, updated_at}` |

`consumption`: `value` (number \| null), `unit` (`"kWh"`, `"Smc"` or `"m³"`, as
given by the provider), `period` (ISO string \| null, see below),
`granularity` (`"hour"` \| `"day"` \| `"month"`), `tou` (`{"F1": n, "F2": n,
"F3": n}` \| null; electricity only), `estimated` (bool: `true` when the
value is the provider's estimate, not a meter reading), `tou_share`
(`{"F1": %, "F2": %, "F3": %}` \| null; percent of the sum of the three bands
(may differ slightly from `value`) with one decimal, computed by the integration
from `tou`; electricity only).

`period` follows `granularity`: `"YYYY-MM-DDTHH:MM"` for `"hour"`, `"YYYY-MM-DD"` for `"day"`, `"YYYY-MM"` for `"month"`. It is
`null` when the provider gives no period or its label cannot be parsed; `value`
is kept in that case.

`consumption_to_date`: `value` (number), `unit` (`"kWh"`), `period`
(`"YYYY-MM"`, the current month), `through` (ISO date: the last day with
consumption; the portal lists the days not published yet with 0, so trailing
zero days are not counted). `value` is the sum of the published days of the month
(a day the provider has not published is left out, nothing is estimated); the
last one or two days may still grow at the next update. Null when the month has
no published day yet, when the read fails (the closed month in `consumption`
is kept), and for every provider but Eni Plenitude electricity. Part of the
consumption block: on a consumption block error it keeps the last success.

`contract`: `offer_name`, `unit_price` (EUR per unit), `fixed_fee_monthly`
(EUR; for `internet` lines it is the monthly fee of the line), `monthly_installment` (EUR, fixed-installment offers only),
`annual_cap` (in `unit`; null when the offer has no cap, even if the provider
sends 0), `end_date` (ISO date), `unit` (the unit `unit_price` and
`annual_cap` refer to, e.g. `"kWh"`, `"Smc"`, `"m³"`), `price_type`
(`"fixed"` \| `"variable"` \| null when the provider does not say),
`price_spread` (EUR per `unit` added to the index for variable offers; null
otherwise; for variable offers `unit_price` is null). Each may be null.

`last_bill`: `amount` (EUR \| null), `currency` (`"EUR"`), `issue_date`,
`due_date` (ISO date \| null), `status` (`"paid"` \| `"unpaid"` \| `"overdue"`
\| `"scheduled"` \| `"unknown"`). `"scheduled"`: paid by direct debit, the
debit still to come on `due_date` (Eni Plenitude; added after contract v1 was
published, additive).

`next_bill`: `amount` (EUR \| null), `date` (ISO date \| null): the provider's
forecast of the next bill. Top level, not part of `last_bill`.

`internet` lines have no consumption: `blocks.consumption.status` is
`"unsupported"` and `consumption` is null, so the state can still be `ok`.

`blocks.<name>.status`: `"ok"` \| `"error"` \| `"unsupported"` \| `"pending"`;
`updated_at`: ISO datetime of the last successful fetch \| null. On `"error"`
the block's object keeps the data of the last success.

## Null versus zero

`null` means the provider did not give the value; the card hides it. `0` is a
real value and is shown. Neither the integration nor the card estimates
missing values.

## Never exposed

Address, POD/PDR, account holder name, email, contract number, invoice
number, credentials and tokens never appear in attributes or logs.
