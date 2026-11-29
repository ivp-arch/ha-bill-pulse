# Changelog

## 0.4.0 (unreleased)

- Eni Plenitude provider: supplies, current offer (name, fixed or variable,
  end date; the customer area does not show the price) and monthly
  consumption. Electricity: the last complete calendar month (the month before
  if it is not complete yet, otherwise null) with the F1/F2/F3 split computed
  from hourly data with the ARERA calendar (clock-change days and holidays
  included). Gas: the last month from the year view (not tried on a real
  account yet). Bills are not read yet: the last bill stays unknown until the
  first real one shows its format.
- Plenitude sign-in keeps only the email, the Gigya session token (about
  30 days) and the Gigya device cookies the session is tied to; the password
  is used once and Home Assistant asks for it again when the session ends.
  The login token and the cookies are redacted in diagnostics. The
  provider uses its own HTTP session because of the portal cookies
  (`Provider.OWN_SESSION`).
- New `consumption.tou_share` attribute: share of each time band (F1, F2, F3) in
  percent with one decimal, computed by the integration from `tou`; null when
  the provider gives no bands.
- The card shows the time bands of electricity consumption in the detail, from
  `tou_share`, as whole percentages.

## 0.3.0 (unreleased)

- Octopus Energy Italy provider: supplies, last consumption (daily electricity,
  monthly gas, as the difference of the two latest meter readings), current
  offer and contract end, last bill per supply with paid, unpaid or overdue
  status.
- Credentials: only the email and a rotating refresh token are stored, the
  password is never kept. Providers now decide which credentials are stored
  (`Provider.stored_credentials()`) and report token rotations through
  `on_credentials_update`.
- Reauthentication reloads the entry through the update listener instead of
  reloading directly (Home Assistant 2026.12 compatibility).
- New contract attributes: `price_type` (`"fixed"` | `"variable"` | null) and
  `price_spread` (EUR per unit over the index for variable offers). NeN leaves
  both null.
- The card shows variable offers as "Variabile" with the spread.
- The email is redacted in diagnostics, together with the refresh token.
- Unit price sensors use the contract's unit (e.g. €/Smc for Octopus gas),
  falling back to the consumption unit.

## 0.2.0 (2026-11-29)

- Bundled dashboard card (`custom:bill-pulse-card`), served by the integration
  and registered as a dashboard resource (no separate card to install). One row
  per supply with expandable detail; closed supplies, expired credentials and
  unavailable entities have their own rows; inherits the Home Assistant theme
  (contrast checked on the default light and dark themes); visual editor with
  `title`, `entities` and `show_closed`.
- New attributes: `provider_name`, `supply_index` and `contract.unit`.
- `consumption.period` is now an ISO date or interval.

## 0.1.0 (2026-11-28)

- First version: NeN provider; one device per supply with summary sensor
  (attribute contract v1) and value sensors; independent consumption, contract
  and bill blocks; reauthentication; options to hide supplies; redacted
  diagnostics.
