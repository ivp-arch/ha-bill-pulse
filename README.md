# Bill Pulse

Home Assistant integration that automatically reads electricity, gas and internet data from Italian providers' customer areas: last consumption, contract (offer, price or monthly fee, installment), last bill and, for internet, the next bill.

Supported providers in this version: **NeN**, **Octopus Energy Italy**, **Eni Plenitude** and **Dimensione** (internet).

> **Unofficial APIs.** Providers do not publish customer APIs: this integration uses the same calls as their web customer areas, which can change without notice and stop working.

## Installation (manual)

1. Copy `custom_components/bill_pulse` into the `custom_components` folder of your Home Assistant configuration.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Bill Pulse**.
4. Choose the provider and enter your customer-area credentials (Dimensione also asks for the one-time code it sends you).

The folder includes `www/`, which holds the dashboard card: copy the whole `custom_components/bill_pulse` folder, not only the Python files. After updating the integration, reload the browser emptying its cache (hard reload) so the new card is loaded. To check the version, open the browser console and look for `BILL-PULSE-CARD 0.6.0`.

Requires Home Assistant 2026.10 or later.

## What it creates

One device per supply (electricity, gas or internet line) on the account, with:

- **Summary**: state (`ok`, `partial`, `unavailable`, `auth_required`, `closed`) and all data as attributes, in the format described in [`docs/attributes-contract.md`](docs/attributes-contract.md). This is the sensor the card reads.
- **Last consumption**, **Unit price**, **Monthly installment**, **Last bill**: created only when the provider gives the value.
- **Monthly fee** (internet lines only): the monthly fee of the line.

Consumption, contract and bill are updated independently (NeN, Octopus and Plenitude: every 6 hours; Dimensione: every hour, which also keeps its portal session alive): if one fails, the others stay current and the failed block keeps its last valid value. The integration options let you hide supplies you don't care about.

If the provider rejects the credentials, Home Assistant asks you to enter the password again.

## Dashboard card

The integration bundles a Lovelace card, `custom:bill-pulse-card`, and registers it by itself: there is nothing else to install. It serves the file at `/bill_pulse/bill-pulse-card.js?v=<version>` and adds it as a dashboard resource (if your dashboards' resources are managed in YAML, it is loaded as an extra frontend module instead).

![Bill Pulse card, light theme](docs/screenshot-light.png)
![Bill Pulse card, dark theme](docs/screenshot-dark.png)

The card shows one row per supply: last consumption, the price (or the monthly instalment or fee) and the bill status. Internet lines are teal, have no consumption line and show a next bill section (amount and date) in the detail. Tapping a row opens the detail (last day or month, with the kWh and share of each time band F1, F2 and F3 for electricity when the provider gives them, last bill, due date, contract facts, when each block was last updated) and a button to open the entity. Closed supplies appear at the bottom, greyed out, and open the same detail, and a supply whose credentials expired shows a message asking to sign in again. The card only presents what the integration provides (see [`docs/attributes-contract.md`](docs/attributes-contract.md)); it inherits the Home Assistant theme. Its interface is in Italian.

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

The visual editor offers the same options. A **Summary** sensor that Home Assistant reports as unavailable (for example after a restart while the provider is down or the credentials were rejected) is shown as "Non disponibile", after the active supplies and not counted among them; this applies both to automatic discovery and to sensors listed in `entities`.

## Providers

### NeN

- **What it reads**: your NeN customer area, with your username and password.
- **Credentials**: email and password are asked only when you add the account and when the session ends. Only the email, a Cognito refresh token and the time of the sign-in are kept, never the password. Each update renews the access token with the refresh token, and a new refresh token, if NeN issues one, is saved. When NeN refuses the refresh token, Home Assistant asks you for the password again. How long the token lasts is set by NeN and is not known (the Cognito default is 30 days); Bill Pulse logs the time since the password sign-in at debug level when the refresh token is renewed and when it is refused.
- **Updating from 0.5.0 or earlier**: an existing NeN account migrates by itself at the first start after the update: it signs in one last time with the stored password and then removes it from the configuration. If that sign-in fails, nothing changes and Home Assistant retries the setup (a wrong password asks you to sign in again).

### Octopus Energy Italy

- **What it reads**: your supplies; the last consumption, as the difference of the two latest meter readings (daily for electricity, monthly for gas); the contract, including variable offers, which the card shows as "Variabile" together with the spread over the index; and the last bill of each supply, with its status (paid, unpaid or overdue).
- **Credentials**: email and password are asked only when you add the account. Only the email and a refresh token are kept, never the password. If Home Assistant stays off for about 7 days the token expires and Home Assistant asks you for the password again.
- **Data source**: the official Octopus Energy Italy Kraken GraphQL API, used in an unofficial way (it is not a published customer API). The queries are adapted from [HomeAssistant-OctopusEnergyIT](https://github.com/samuelebistoletti/HomeAssistant-OctopusEnergyIT) by Samuele Bistoletti (MIT license, see `NOTICE`).

### Eni Plenitude

- **What it reads**: your supplies and the current offer (name, fixed or variable, end date; the customer area does not show the price). Electricity: the last complete calendar month, with the F1, F2 and F3 split computed from the hourly data with the ARERA calendar; if that month is not complete yet, the month before is used, otherwise the value is empty. If the portal is missing hourly values for some day of the month (seen on the October 2026 clock-change day), that month has no split, only its total. Gas: the last month from the year view (not tried on a real account yet). The bill is not available yet: its format stays unknown until the first real bill, so the last bill is shown as unknown.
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
