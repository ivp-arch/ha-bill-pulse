# Month-to-date consumption — design

Date: 2026-12-11. Status: approved by the user (short design, version 0.8.0).

## Intent

The card shows the last complete month (with F1/F2/F3 bands). The user also
wants the current month while it runs, as the Plenitude app shows it
(October, November and December so far).

## Goals

- New additive attribute `consumption_to_date` on the summary sensor:
  `{value, unit, period, through}` (e.g. `41.03`, `"kWh"`, `"2026-12"`,
  `"2026-12-07"`). `null` when the provider does not give it or the current
  month has no day yet.
- Card: in the open row, a section "DICEMBRE 2026 · IN CORSO" under the KPI
  tiles with the value and "dati fino al 7 dic"; absent when the attribute is
  `null` (canvas artboard "Luce: mese in corso", variant "sezione", chosen by
  the user).

## Non-goals

- Bands for the current month.
- Other providers and Plenitude gas (monthly readings or closed supplies).
- Estimates of the rest of the month.

## Approaches

- **A — new additive attribute (chosen by the user).** One more request per
  update (Plenitude month view of the current month); `contract_version`
  stays 1.
- B — A plus partial-month bands: one hourly request per new day, more code;
  rejected for now.
- C — current month in `consumption`: changes the meaning of an attribute
  (contract v2) and loses the bands of the closed month; rejected.

## Decisions

- Source: the Plenitude month view (`_month_days`) for the current local
  month; value = sum of the published days (rounded to 3 decimals), `through`
  = the last published day. *(Controller's call.)*
- All published days count, as in the app; the last 1–2 days may still grow.
  The Energy statistics keep their rule (days at least 3 days old), so the
  card can be a couple of days ahead of the dashboard. *(Controller's call,
  told to the user.)*
- A missing day inside the month is skipped (no estimate); `through` stays
  the last published day. *(Controller's call.)*
- A failure of the extra request leaves `consumption_to_date` `null` for that
  update without failing the consumption block. *(Controller's call; the
  builder may keep the last value instead if it fits the block model better —
  say which.)*
- Not cached across updates (the month changes every day).
- Card computes nothing: it formats the value with the existing kWh format,
  the month label from `period` and the day from `through` by splitting
  strings.

## Left to the builder

- Where the new field lives in `models.py` (e.g. on `Consumption` or beside
  it) and how the coordinator carries it.
- Card test fixtures (regenerate from the contract code).
