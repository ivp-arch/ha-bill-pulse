# Changelog

## 0.6.0 (2026-11-30)

- NeN no longer stores the password. `entry.data` holds the email
  (`username`), the Cognito refresh token (`refresh_token`) and the time of the
  password sign-in (`signed_in_at`); each update renews the access token with
  the refresh token. The password is used only at sign-in and in reauth.
- Automatic migration: an existing NeN entry (with the stored password) signs
  in one last time at the first start after the update, saves the refresh token
  and removes the password. If that sign-in fails because of the network,
  nothing is changed and Home Assistant retries the setup; if NeN rejects the password,
  Home Assistant asks for it again.
- When NeN refuses the refresh token (expired or revoked), Home Assistant asks
  for the password again (reauth). The lifetime is set by NeN and unknown
  (Cognito default: 30 days); the time since the password sign-in is logged at
  debug level when the refresh token is renewed and when it is refused.
- A rotated refresh token is saved through `on_credentials_update`; the update
  listener recognises it as its own change, so it does not reload the entry.

## 0.5.0 (2026-11-30)

- Dimensione provider and the new `internet` utility: one supply per fixed
  internet line, with the offer name, the monthly fee (`contract.fixed_fee_monthly`),
  the last bill with its status (paid, unpaid or overdue) and the next bill.
  There is no consumption for internet: that block is `unsupported`. Data comes
  from the unofficial Dimensione customer area (Laravel/Inertia), read once per
  update; the router and PPPoE credentials, tax code, IBAN and the other
  personal data the portal returns are never read or stored.
- Login with password and one-time code (OTP), in the config flow and in
  reauth. New provider interface for it: `Provider.OTP`, `async_start_login`,
  `async_complete_login`, and the `OtpRejected` and `OtpExpired` errors. The
  password is held only in memory while the flow runs.
- Dimensione session: only the email, the two portal session cookies and the
  sign-in time are stored, never the password or the code. The session lasts
  2 hours and is renewed by the hourly update (`POLL_INTERVAL`); there is no
  "remember me", so after an outage longer than about 2 hours Home Assistant
  asks for the password and a new code. The cookies are redacted in
  diagnostics. The provider uses its own HTTP session (`OWN_SESSION`).
- New `next_bill` attribute (amount and date of the next bill, null when the
  provider gives none) and `internet` as a `utility` value; both additive, the
  contract version stays. See `docs/attributes-contract.md`.
- New sensor "Canone mensile" (monthly fee, internet only). The instalment
  sensor stays for electricity and gas only.
- The card shows internet lines with a teal colour, a next bill section
  (amount and date) and no consumption line; its description now mentions
  internet.

## 0.4.0 (2026-11-29)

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

## 0.3.0 (2026-11-29)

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
