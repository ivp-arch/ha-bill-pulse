# Bill Pulse

Home Assistant integration that automatically reads electricity, gas and internet data from Italian providers' customer areas: last consumption, contract (offer, price or monthly fee, installment), last bill and, for internet, the next bill.

Supported providers in this version: **NeN**, **Octopus Energy Italy**, **Eni Plenitude** and **Dimensione** (internet).

> **Unofficial APIs.** Providers do not publish customer APIs: this integration uses the same calls as their web customer areas, which can change without notice and stop working.

## Installation

### Home Assistant Marketplace (2026.11 or later)

1. Settings → Marketplace → menu (⋮) → **Add from link** (requires connecting a GitHub account).
2. Enter `ivp-arch/ha-bill-pulse`.
3. Install "Bill Pulse" and restart Home Assistant.
4. Settings → Devices & services → Add integration → **Bill Pulse**.

Updates then appear in Home Assistant with each release. Bill Pulse is not in the default catalogue: it is added as a custom repository.

### Manual

1. Copy `custom_components/bill_pulse` into the `custom_components` folder of your Home Assistant configuration.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Bill Pulse**.
4. Choose the provider and enter your customer-area credentials (Dimensione also asks for the one-time code it sends you).

The folder includes `www/`, which holds the dashboard card: copy the whole `custom_components/bill_pulse` folder, not only the Python files. After updating the integration, reload the browser emptying its cache (hard reload) so the new card is loaded. To check the version, open the browser console and look for `BILL-PULSE-CARD 0.10.0`.

Requires Home Assistant 2026.10 or later.

## What it creates

One device per supply (electricity, gas or internet line) on the account, with:

- **Summary**: state (`ok`, `partial`, `unavailable`, `auth_required`, `closed`) and all data as attributes, in the format described in [`docs/attributes-contract.md`](docs/attributes-contract.md). This is the sensor the card reads.
- **Last consumption**, **Unit price**, **Monthly installment**, **Last bill**: created only when the provider gives the value.
- **Monthly fee** (internet lines only): the monthly fee of the line.

Electricity and gas also write statistics for the [Energy dashboard](#energy-dashboard). The **Last consumption** sensors have no `state_class` on purpose: providers publish consumption days or months late, so a sensor would book it on the day it was read. Use the Bill Pulse statistics in the Energy dashboard instead; they carry the time the consumption happened.

Consumption, contract and bill are updated independently (NeN, Octopus and Plenitude: every 6 hours; Dimensione: every hour, which also keeps its portal session alive): if one fails, the others stay current and the failed block keeps its last valid value. The integration options let you hide supplies you don't care about.

If the provider rejects the credentials, Home Assistant asks you to enter the password again.

## Dashboard card

The integration bundles a Lovelace card, `custom:bill-pulse-card`, and registers it by itself: there is nothing else to install. It serves the file at `/bill_pulse/bill-pulse-card.js?v=<version>` and adds it as a dashboard resource (if your dashboards' resources are managed in YAML, it is loaded as an extra frontend module instead).

![Bill Pulse card, light theme](docs/screenshot-light.png)
![Bill Pulse card, dark theme](docs/screenshot-dark.png)

The card shows one row per supply: last consumption, the price (or the monthly instalment or fee) and the bill status. Internet lines are teal, have no consumption line and show a next bill section (amount and date) in the detail. Tapping a row opens the detail (last day or month, the month in progress so far when the provider gives it, the kWh and share of each time band F1, F2 and F3 for electricity when the provider gives them, last bill, due date, contract facts, when each block was last updated) and a button to open the entity. Closed supplies appear at the bottom, greyed out, and open the same detail, and a supply whose credentials expired shows a message asking to sign in again. The card only presents what the integration provides (see [`docs/attributes-contract.md`](docs/attributes-contract.md)); it inherits the Home Assistant theme. Its interface is in Italian.

| Option | Default | Meaning |
|---|---|---|
| `title` | `Casa` | Card title |
| `entities` | all | List of **Summary** sensors to show; empty shows every visible Bill Pulse supply (hidden entities are skipped) |
| `show_closed` | `false` | Also show closed supplies |

```yaml
type: custom:bill-pulse-card
title: Casa
show_closed: false
entities:
  - sensor.home_luce_riepilogo
  - sensor.home_gas_riepilogo
```

The visual editor offers the same options.

**Colours.** By default the card follows the Home Assistant theme. To restyle it (for example with card_mod on a wrapping card), set any of its `--bp-*` variables on the card, on its `ha-card` (the usual card_mod target) or on an element around it: a value set there wins over the default. The main ones are `--bp-card` (tiles), `--bp-surface` (open row), `--bp-divider`, `--bp-text`, `--bp-muted` (secondary text) and `--bp-link`; status and utility colours are `--bp-ok`, `--bp-warn`, `--bp-error` (and their `-bg` tints), `--bp-neutral-bg`, `--bp-electric-fg`/`-bg`, `--bp-gas-fg`/`-bg`, `--bp-internet-fg`/`-bg`. Contrast is tested only with the defaults.

A **Summary** sensor that Home Assistant reports as unavailable (for example after a restart while the provider is down or the credentials were rejected) is shown as "Non disponibile", after the active supplies and not counted among them; this applies both to automatic discovery and to sensors listed in `entities`.

## Energy dashboard

Bill Pulse writes **external statistics** that you can add to Home Assistant's Energy dashboard. For every electricity or gas supply that has history it imports:

- a consumption statistic (kWh for electricity, m³ for gas), written with the time the consumption happened, not the time Bill Pulse read it (portals publish data days or a month late);
- an energy cost statistic: consumption × energy price, **energy only** (no fixed fees, system charges or VAT). It is an estimate, not the bill: the bills stay in the card and in the "Last bill" sensors.

Statistic names are "<Provider> <Luce/Gas> – consumi" and "<Provider> <Luce/Gas> – costo energia (stima)" (for example "Eni Plenitude Luce – consumi"). Internet has no statistics.

**Adding them to the dashboard**: in the Energy dashboard settings, add an electricity grid consumption or gas source and pick the Bill Pulse consumption statistic of the supply; for costs choose the option that uses an entity tracking the total costs (Italian UI of Home Assistant 2026.11: "Utilizza un'entità che tenga traccia dei costi totali") and pick the "– costo energia (stima)" statistic of the same supply. Leave energy export, gas flow rate and power sensors empty. The price-entity and fixed-price options are disabled for external statistics, which is why Bill Pulse writes the cost itself. Tried on Home Assistant 2026.11.0; the wording may differ in other versions.

### Prices

- Octopus and NeN: the contract price (Octopus gas €/Smc is used as €/m³).
- Eni Plenitude electricity: the portal does not show the price, so enter it in the options of the Bill Pulse entry, in €/kWh, up to 5. Without it only the consumption is imported.
- Eni Plenitude gas never gets a cost: the contract has no price and the option is for electricity only.
- The first price a supply ever gets also costs the history already imported. A later price change applies from then on; the cost already written keeps the price of its time. Clearing the Plenitude price stops the cost (the rows already written stay).

### What is imported, and when

Only final periods are imported, once, and appended: written periods are not re-read or rewritten by the regular import (see [Rewriting from a day](#rewriting-from-a-day) to do it on request), so the sums never jump backwards. Hours missing from a day stay missing (nothing is estimated), and estimated provider values are not imported where the provider marks them.

- **Eni Plenitude electricity**: hourly values of days at least 3 days old (the portal publishes about 2 days late). On clock-change days the portal may send fewer values than the day has hours (25 October 2026: 21 values for 25 hours, adding up to the day's total): each value is then placed at its own start time, so the day's total is kept and some hours stay empty. The history is backfilled from the start of the offer's validity, at most 13 months back, in batches of at most 31 days per supply per update (every 6 hours), so a first start does not send hundreds of requests. **Plenitude gas**: closed months.
- **Octopus gas**: the interval between two actual readings, written at local midnight of the day after the earlier reading (readings are taken at month end, so the 1st of the consumed month). **Octopus electricity**: daily values, 100 measurements per update.
- **NeN electricity**: daily values (2G meters only). **NeN gas**: closed real months.
- Monthly and interval values are written as one value at the start of the period, so they appear on the first day in day views and are exact in month and year views. They are not spread over the days.
- Gas read in Smc (standard cubic metres) is written as m³, as the Energy dashboard does not accept Smc.

### Rewriting from a day

The `bill_pulse.reimport_statistics` action (Developer tools → Actions) reads the history again from the provider, from a given day on, for every electricity and gas supply of one entry, and rewrites consumption and energy cost with the later sums recomputed. Use it to recover a day the regular import skipped (for example Eni Plenitude 25 October 2026 with versions before 0.9.0). Statistic ids do not change, so the Energy dashboard needs no new configuration.

```yaml
action: bill_pulse.reimport_statistics
data:
  config_entry_id: <the Bill Pulse entry>
  start_date: "2026-10-25"
```

- Each supply is read in full first and written in one go: if the provider fails, nothing of that supply changes.
- Hours the provider does not give again keep their value. Unchanged hours keep their cost (the price they were imported with); new or changed hours are costed at the current price.
- The response lists, per consumption statistic, the hours rewritten, the hours changed and the change of the total.
- Plenitude history goes back at most to the offer start (13 months at most): a reimport cannot reach further. Rewriting many months sends one request per day.

### Known limits

- Plenitude electricity history starts at the offer validity start; a month that shows 0 in the Plenitude gas year view means "not read" and is not told apart from a real reading, and real and estimated gas readings are not told apart either.
- Octopus electricity: a page of 100 measurements without any valid interval stalls the backfill. A self-reading and a distributor reading on the same day leave a gap, and an estimated reading in the middle of the series leaves a permanent gap.
- NeN electricity with monthly values only (1G meters) has no history. NeN corrections of already imported periods are never imported.
- If the contract price cannot be read, an active supply that should have a cost waits for a later update (its statistics are postponed, nothing is lost) and a closed one is imported without cost; while the price stays unreadable, the history of an active supply stays postponed. NeN keeps the other contract fields up to date meanwhile.
- The "skipped" state of Plenitude history is kept only in memory, so after a restart the portal is asked again.

### Keeping and deleting

Statistics are kept when a supply is excluded in the options or the entry is removed (they are your history): the integration never removes them. An excluded supply continues from its last row if included again.

### Icon

The integration icon is in `custom_components/bill_pulse/brand/`.

## Providers

### NeN

- **What it reads**: your NeN customer area, with your username and password.
- **Credentials**: email and password are asked only when you add the account and when the session ends. Only the email, a Cognito refresh token and the time of the sign-in are kept, never the password. Each update renews the access token with the refresh token, and a new refresh token, if NeN issues one, is saved. When NeN refuses the refresh token, Home Assistant asks you for the password again. How long the token lasts is set by NeN and is not known (the Cognito default is 30 days); Bill Pulse logs the time since the password sign-in at debug level when the refresh token is renewed and when it is refused.
- **Updating from 0.5.0 or earlier**: an existing NeN account migrates by itself at the first start after the update: it signs in one last time with the stored password and then removes it from the configuration. If that sign-in fails, nothing changes and Home Assistant retries the setup (a wrong password asks you to sign in again).

### Octopus Energy Italy

- **What it reads**: your supplies; the last consumption, as the difference of the two latest meter readings (daily for electricity, monthly for gas); the contract, including variable offers, which the card shows as "Variabile" together with the spread over the index; and the last bill of each supply, with its status (paid, unpaid or overdue). The bill amount is the bill's own total (its charges minus its credits); when Octopus does not give those totals the amount is left empty and the dates and status are kept.
- **Credentials**: email and password are asked only when you add the account. Only the email and a refresh token are kept, never the password. If Home Assistant stays off for about 7 days the token expires and Home Assistant asks you for the password again.
- **Data source**: the official Octopus Energy Italy Kraken GraphQL API, used in an unofficial way (it is not a published customer API). The queries are adapted from [HomeAssistant-OctopusEnergyIT](https://github.com/samuelebistoletti/HomeAssistant-OctopusEnergyIT) by Samuele Bistoletti (MIT license, see `NOTICE`).

### Eni Plenitude

- **What it reads**: your supplies and the current offer (name, fixed or variable, end date; the customer area does not show the price). Electricity: the last complete calendar month, with the F1, F2 and F3 split computed from the hourly data with the ARERA calendar; if that month is not complete yet, the month before is used, otherwise the value is empty. If the portal sends fewer hourly values than a day has hours (seen on the October 2026 clock-change day), each value is placed at its own start time; if a day still cannot be placed, that month has no split, only its total. Electricity also gets the month in progress: the sum of the days the portal has published so far and the last such day (one more request per update). The last one or two days may still grow at the next update, so the card can be a couple of days ahead of the Energy dashboard, which imports only days at least 3 days old. Gas: the last month from the year view (not tried on a real account yet). Bill: the latest bill of the account (total, issue and due dates, paid or to pay) and the expected issue date of the next one, without its amount. The portal marks a bill paid by direct debit as paid as soon as it is issued: until its due date it is shown as "In addebito" (`scheduled`), then as paid; before the first bill, the last bill is shown as unknown. The bill list belongs to the account, so with electricity and gas on the same account both supplies show the same bill.
- **Credentials**: email and password are asked only when you add the account and when the session ends. The sign-in gives a Gigya session of about 30 days: only the email, the session token and the Gigya device cookies the session is tied to are kept, never the password. When the session expires, Home Assistant asks you for the password again.
- **Data source**: the Eni Plenitude web customer area, an unofficial portal with no published API. The sign-in is the most fragile part: if the portal changes it, the integration may stop working until it is updated. The protocol follows [ha-plenitude](https://github.com/paoloaq/ha-plenitude) by paoloaq (MIT license, see `NOTICE`).

### Dimensione

- **What it reads**: your internet lines (fixed lines only), with the offer name, the monthly fee, the last bill with its status (paid, unpaid or overdue) and the next bill (amount and date). Internet has no consumption: that block is not provided. Router and PPPoE credentials, tax code, IBAN, address, holder name and the other personal data the portal returns are never read or stored.
- **Login and session**: the portal asks for a one-time code (OTP) sent to you, so adding the account asks for email, password and then the code. The same happens when Home Assistant asks you to sign in again. The portal session lasts 2 hours and there is no "remember me": the hourly update keeps it alive, but if Home Assistant cannot reach the portal for more than about 2 hours (an outage, a long restart), the session ends and Home Assistant asks for the password and a new code.
- **What is stored**: only the email, the two portal session cookies and the time of the sign-in. Neither the password nor the code is ever kept: the password is held in memory only while you complete the form.
- **Data source**: the Dimensione web customer area (`area-clienti.dimensione.com`), an unofficial portal with no published API. The pages can change without notice and stop the integration until it is updated.

## Personal data

- Credentials are stored in the Home Assistant configuration and therefore **in backups too**. Each provider decides what is kept: NeN only the email, a refresh token and the sign-in time (never the password), Octopus Energy Italy only the email and a refresh token, Eni Plenitude only the email, the session token and the Gigya device cookies, Dimensione only the email, the two session cookies and the sign-in time (never the password or the one-time code).
- Address, POD/PDR, contract and invoice numbers, and (Dimensione) router and PPPoE credentials, tax code and IBAN never appear in entity attributes, logs or diagnostics.

## Development

See [`CLAUDE.md`](CLAUDE.md) for architecture, invariants and commands (`pytest -q`, `npm ci && npm test`).

## Credits

The Octopus Energy Italy client is adapted from [HomeAssistant-OctopusEnergyIT](https://github.com/samuelebistoletti/HomeAssistant-OctopusEnergyIT) by Samuele Bistoletti (MIT license, see `NOTICE`).

The NeN client is adapted from [nen-hacs-component](https://github.com/abonforti/nen-hacs-component) by Alessio Bonforti (MIT license, see `NOTICE`).

The Eni Plenitude client follows the protocol documented by [ha-plenitude](https://github.com/paoloaq/ha-plenitude) by paoloaq (MIT license, see `NOTICE`); the code is rewritten, not copied.

## License

MIT.
