# Changelog

## 0.10.0 (2026-12-15)

- Eni Plenitude: the last bill is read (total, issue and due dates, paid,
  to pay or overdue), and `next_bill` gets the expected issue date of the next
  bill (without amount, so the card does not show it). Before, the bill was
  always unknown.
- New bill status `scheduled` (card: "In addebito · <due date>", neutral pill;
  tile "ADDEBITO"): a Plenitude bill paid by direct debit until its due date,
  since the portal marks it paid as soon as it is issued. Dashboards reading
  `last_bill.status` may need the new value.

## 0.9.0 (2026-12-12)

- Eni Plenitude: a clock-change day whose hourly values are fewer than its
  hours (25 October 2026: 21 values for 25 hours) is no longer dropped: each
  value is placed at its own start time, so the day's total is the portal's and
  the month gets its time bands. Before, the day was missing from the Energy
  dashboard statistics (about 4 kWh in October 2026).
- New `bill_pulse.reimport_statistics` action: rewrites consumption and energy
  cost from a given day on, recomputing the later sums, with the same statistic
  ids. Each supply is read in full before anything is written.

## 0.8.2 (2026-12-11)

- Card: the internet fee tile reads "CANONE MESE" with the amount alone, so it
  no longer wraps on a narrow card.
- Card: every `--bp-*` colour variable can now be set from outside the card
  (card_mod, a wrapping card); before, the card's own defaults always won.
- README: why the "Last consumption" sensors have no `state_class`, and the
  card's colour variables.

## 0.8.1 (2026-12-11)

- Eni Plenitude keeps its closed months (total and time bands) across Home
  Assistant restarts, in a store of its own (`.storage/bill_pulse.cache.<entry>`,
  removed with the entry): a restart no longer reads the month again (about 30
  requests).
- After a failed update at the start of a month, the last month is no longer
  shown as the month in progress.
- Diagnostics include `consumption_to_date`.
- Octopus: the bill amount is the bill's own total (gross charges minus gross
  credits). It used the debt position's expected amount, which also holds the
  balance still open when the bill was issued (a 24,09 € bill showed 46,30 €).
  When the totals cannot be read the amount is empty; dates and status stay.
- Card: shorter tile labels ("NOV 2026", "FATTURA") that fit a narrow card;
  tile values aligned.
- Installation from the Home Assistant Marketplace ("Add from link") once the
  repository is public; HACS validation workflow.

## 0.8.0 (2026-12-11)

- Month in progress for Eni Plenitude electricity: new attribute
  `consumption_to_date` (`value`, `unit`, `period`, `through`), the sum of the
  days the portal has published so far this month and the last such day (the
  portal lists the days not published yet with 0: the month runs up to the
  last day with consumption); null
  for the other providers and before the first published day. Additive:
  `contract_version` stays 1. One more request per update.
- Card: in the detail, a section "<MESE> <ANNO> · IN CORSO" between the tiles
  and the time bands, with the value and "dati fino al <giorno>".

## 0.7.0 (2026-11-30)

- Energy dashboard statistics. Per electricity or gas supply with history, two
  external statistics: consumption (kWh or m³) written with the time it
  happened, and "energy cost (estimate)" = consumption x energy price, energy
  only (no fixed fees, charges or VAT; not the bill). Names: "<Provider>
  <Luce/Gas> – consumi" and "<Provider> <Luce/Gas> – costo energia (stima)".
  In the Energy dashboard settings, pick the consumption statistic as the
  source and the cost statistic as the source of its total costs (the exact
  wording depends on the Home Assistant version). Bill Pulse writes the cost
  itself because the dashboard only applies a price entity to entity sources.
- Prices: the contract price (Octopus gas EUR/Smc used as EUR/m³; NeN) or, for
  Plenitude electricity, a new option "Prezzo energia luce" (EUR/kWh, max 5).
  The first price ever also costs the history already imported; later changes
  apply from then on; clearing the option stops the cost. Plenitude gas has no
  cost (no contract price; the option is for electricity only).
- History: only final periods, imported once and appended. Plenitude:
  electricity days at least 3 days old (hourly), backfilled up to 13 months
  from the offer validity start, at most 31 days per supply per 6-hour update; gas closed
  months. Octopus: gas intervals between two actual readings (written at local
  midnight of the day after the earlier reading); electricity daily, 100 measurements per update.
  NeN: electricity daily (2G meters only), gas closed real months. Monthly and
  interval values appear on the first day in day views; Smc is written as m³.
- History never imports estimated provider values where the provider marks
  them.
- New provider methods `async_fetch_history(supply, after)` (optional) and
  `price_readable(supply)` (default true; NeN returns false when this update's
  price read failed, so its contract stays fresh with no price and the importer
  postpones an active supply instead of stopping the cost), and the `Reading`
  model. Import errors are logged without values and never fail the update.
- Statistics are kept when a supply is excluded or the entry is removed; the
  integration never removes them. The per-supply price used is kept in a small
  Store, removed with the entry.
- Known limits: Octopus electricity backfill stalls on a page of 100 without a
  valid interval, a same-day self-reading and distributor reading leaves a gap,
  an estimated reading in the middle leaves a permanent gap; NeN 1G electricity
  has no history and NeN corrections are not imported; a Plenitude gas month
  with 0 is taken as not read and real and estimated readings are not told
  apart; while a price cannot be read, the history of an active supply that
  should have a cost is postponed and a closed one is imported without cost.
- Integration icon (`brand/icon.png`, `icon@2x.png`).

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
