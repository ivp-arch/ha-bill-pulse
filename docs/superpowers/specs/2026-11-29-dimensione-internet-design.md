# Dimensione internet in Bill Pulse — design

Date: 2026-11-29. Status: approved direction, written for planning (plan 5,
version 0.5.0).

## Intent

The user wants the home internet line next to electricity and gas in Bill
Pulse: one card for the house, same rows, same detail. A flat fibre line has no
meter worth reading, so what matters is money and dates: what the line costs
each month, the last bill and whether it is paid, and the next bill. The
provider is **Dimensione** (FTTH on Open Fiber). The user does not want line
speed or line status, does not want mobile SIMs, and has no phone line with
Dimensione (the VoIP page of the portal is empty). Fastweb, a past provider,
is out of scope.

## Goals

- A Dimensione provider: one config entry per account, one supply per internet
  service, with the contract block (offer, monthly fee) and the bill block
  (last bill, status, next bill).
- A new utility `internet`, additive in the attribute contract
  (`contract_version` stays 1).
- The card shows internet rows as in the approved mockup (canvas "Bill Pulse",
  artboard "Card casa con internet e telefono"), adapted below.

## Non-goals

- Line speed, connection status, `last_seen_at`, IP addresses, router data.
- Mobile SIMs, VoIP lines, Fastweb.
- Promotion end and commitment end dates: the portal has a
  `contract_promotion_info_data` list (empty for this account, shape unknown)
  and no commitment date at all. Attributes for them are added only when real
  data shows them (controller's call: no speculative attributes).
- Energy dashboard statistics.

## Anti-goals

- Any secret from the portal ending up in `entry.data`, attributes, states,
  logs, diagnostics or test fixtures with real values. Portal responses carry
  the holder's name, tax code (codice fiscale), phone, email, PPPoE username
  and password, router admin accounts and passwords, IP addresses, the
  installation address, IBAN and payment method. Only the fields listed under
  "Data mapping" are read; everything else is dropped at parse time.
- Storing the password.

## Constraints

- Repo rules in `CLAUDE.md` (invariants, English code, Italian UI, card computes
  nothing, `--bp-*` colours with contrast tests on HA default themes).
- Python 3.14, HA 2026.10.4 in tests; real HA 2026.11.0 in ha-test.
- The portal is unofficial; login and endpoint details stay inside the adapter.

## What the portal is (from a HAR of 2026-11-29, shapes only)

`https://area-clienti.dimensione.com`, Laravel + Inertia.js. Each page answers
JSON when requested with the Inertia headers (`X-Inertia: true`,
`X-Inertia-Version`, `X-Requested-With: XMLHttpRequest`, `X-XSRF-TOKEN`):
`{component, props, url, version, ...}`.

Sign-in, as recorded:

1. `POST /login` JSON `{email, password, remember}` → 302 to `/otp`.
2. `GET /otp` (Inertia page `component` 14 chars).
3. `POST /otp` JSON `{session_token (64 chars), otp_code (digits)}` → 302 to
   `/dashboard`.

Not visible in the HAR (Chrome strips cookies from the export): cookie names,
the source of `session_token` (the `/otp` page props or the redirect URL), the
initial `X-Inertia-Version`, how the OTP is delivered (email or SMS) and how
long a "remember" session lasts. The user does not know how often the portal
asks for the OTP.

Pages read: `GET /dashboard` (component `Dashboard`: `services`,
`invoices_data`), `GET /fatture` (`InvoicesPage`: `invoices_data`),
`GET /servizi` (`ActiveServicesPage`: `services`). `GET /linee-voip` is
empty for this account and not read.

## Approaches

1. **OTP in the config flow, "remember" session stored (chosen).** The flow
   asks email and password, then a second step asks the OTP code. `entry.data`
   keeps the email and the portal's session cookies needed to stay signed in
   (the "remember" cookie at least), never the password or the code. When the
   portal no longer accepts the session, `ProviderAuthError` → HA reauth,
   which asks password and a new OTP. Same pattern as Plenitude (token +
   cookies, no password).
2. Password stored, only the OTP asked on expiry (via a repair or reauth with
   a code-only step). Slightly more convenient, but the password lands in
   backups and no login can complete without the user anyway. Rejected.
3. Manual data entry (fee, dates) without an adapter. Robust, but loses the
   bills, which are the main value. Rejected.

## Decisions (user)

- Approach 1.
- Row name "Internet"; internet colour teal (mockup lever "verde acqua"):
  light `#0f6b5a` on `rgba(20,184,166,0.14)`, dark `#6fd6c0` on
  `rgba(45,212,191,0.18)`, as `--bp-internet-*` variables, contrast-tested
  like the others.
- Card section "Scadenze" of the mockup becomes the next bill only (see Card);
  commitment end removed; promotion end deferred with the attribute.

## Data mapping

Supply (from `props.services[]`, keep only `type == "fisso"`):

- key: `internet-{contract_id}`; `contract_id` and `order_id` live only in
  `private_ref`.
- `utility`: `internet`; status: `state == "open"` → active, any other value →
  closed (debug log with the value only if it is in a short allow-list of
  known states; otherwise "unknown state").
- consumption block: `BlockNotSupported`.

Contract block (same service object):

- `offer_name` ← `name`.
- `fixed_fee_monthly` ← `monthly_price` (EUR, VAT included). Existing
  attribute, documented today as the fixed fee of energy offers; for internet
  it is the monthly fee. Doc updated to say so.
- `unit`, `unit_price`, `annual_cap`, `monthly_installment`, `end_date`,
  `price_type`, `price_spread`: null.
- When `billing_period` is not `"1"` (monthly), `fixed_fee_monthly` is null
  and a debug line is written (no conversion: we estimate nothing).

Bill block (from `props.invoices_data.invoices`, any page that carries it;
`/fatture` preferred):

- last bill = the invoice with the latest `date` (sorted by us, not list
  order); only `type == "fattura"`.
- `amount` ← `amount`; `issue_date` ← `date`; `due_date` ← `due_date` (date
  part).
- `status`: `is_paid` → `paid`; not paid and `is_due` → `overdue`; not paid and
  not due → `unpaid`; `payment_pending` or `in_payment_order` while not paid →
  `unpaid`. Observed values: all four invoices `state: "paid"`, `is_paid:
  true`; `is_due` is true on paid past invoices, so `is_paid` wins.
- New **top-level** attribute **`next_bill`** `{amount, date}` (EUR, ISO date) ←
  `contract_total_next_invoice` and `recurring_next_date` (`dd/mm/yyyy`) of
  the service; null for energy providers. It is the provider's own figure,
  not our estimate. Filled by the bill block (its status and `updated_at`
  cover it) but independent of `last_bill`: a new line can have `next_bill`
  and no invoice yet (`last_bill` null). *(Controller's call.)*
- One internet line per account. Invoices are account-level and the HAR shows
  no field linking an invoice to a contract, so with more than one `fisso`
  service the bills go to the first one only (sorted by `contract_id`) and a
  debug line says so. *(Controller's call.)*

Multiple customer codes (`ts_codes`) on one login: only the selected one is
read; a second code is out of scope (logged once at debug).

## Session (after the probe of 2026-11-29)

The portal sets no "remember" cookie: the Laravel session cookie
(`dimensione_area_clienti_session`) and `XSRF-TOKEN` last 2 hours from the
last request. User's decision: poll every hour to keep the session alive,
store the two cookies of the successful login (once, not on every response)
with the email, never the password; after an outage longer than 2 hours HA
asks for password and a new OTP.

## Session and errors

- Sign-in chain and Inertia headers implemented in a `dimensione_api.py`
  client with its own aiohttp session (`OWN_SESSION = True`).
- Session expired = the portal answers 401/419, a redirect to `/login` or
  `/otp`, or an HTML page instead of Inertia JSON → `ProviderAuthError`
  (only the user can complete a login: there is no silent re-login).
- 409 with `X-Inertia-Location` (asset version changed) → refresh the version
  and repeat once; then a block error.
- Everything else is a transient block error, as for the other providers.
- Session length, what is stored and the poll interval: see "Session (after
  the probe of 2026-11-29)" above (cookies saved once at login, hourly poll,
  reauth after an outage longer than about 2 hours).
- **Spike first, on the real portal with the user present** (first task of the
  plan): a throwaway probe run on the user's PC or a debug build in ha-test
  performs the real login with the user's OTP and records shapes only (cookie
  names and lifetimes, `session_token` source, Inertia version, the answers to
  a wrong OTP and to an expired session, no values). The fake portal in the
  tests is built from what the spike records, not invented. *(Controller's
  call.)*

## Config flow

- Provider choice → email + password → OTP step (one text field, digits) →
  entry. Wrong OTP → error on the same step, can retry; a fresh login if the
  portal says the code expired.
- Reauth: same two steps; entry data replaced with email + new session; reload
  through the listener (CLAUDE.md rule).
- Italian strings for the new step in `strings.json` = `it.json`, English keys
  in `en.json`.

## Card

- Internet rows: router icon (inline SVG as in the mockup), teal tone.
- Row: name "Internet", provider name, third line = next bill
  ("Prossima fattura 29,90 € · 1 dic") when `next_bill` is present, else the
  offer name; right side = `fixed_fee_monthly` with label "AL MESE" (instead
  of "PREZZO"); bill pill as for energy.
- Detail: KPI tiles CANONE (`fixed_fee_monthly`), ULTIMA FATTURA, STATO;
  section "PROSSIMA FATTURA" (amount and date) when `next_bill` is present;
  facts: Offerta; updates: Contratto and Fattura only (the unsupported
  consumption block is hidden; check what the card does today for
  `unsupported` and keep it consistent).
- Nothing is computed: no "in N giorni", no warning tones from dates.
- Mockup canvas updated to match (internet artboard) after the plan is
  approved; real-HA screenshots replace the mockup as reference after the
  test.

## Sensors

Value sensors follow the existing pattern; for internet only those whose
source exists: monthly fee (new, from `fixed_fee_monthly`, EUR) and last bill
amount; a next bill amount sensor is the builder's call if it fits the
existing value-sensor pattern without special cases. No consumption or unit
price sensors for internet. The monthly fee sensor is **internet only** (a
utility filter on the description), so energy supplies get no new entity.
*(Controller's call.)*

## Testing

- Anonymous fixtures built from the recorded shapes with fake values
  (including fake router and PPPoE passwords, tax code and address) and a test
  that none of those fake secrets appears in states, attributes, logs or
  diagnostics.
- Fake portal for the two-step login (wrong OTP, expired code, expired
  session as 401/419/redirect/HTML, 409 version change).
- Config flow with OTP step and reauth, without skipping entry setup (the
  Plenitude lesson: the first setup must not ask for reauth).
- Card tests for the internet row, the next-bill section, colours and
  contrast; no "null"/"undefined".

## Left to the builder

- Exact cookie handling after the spike (which cookie keeps the session).
- Where `session_token` comes from (OTP page props or redirect).
- Value sensor naming and translation keys.
- Fixture layout.

## Open, to learn on real HA

- How long the session lasts (logged).
- OTP delivery channel (only affects the wording of the OTP step).
- Shape of `contract_promotion_info_data` when a promotion exists.
