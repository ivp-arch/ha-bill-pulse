# Energy dashboard statistics — design

Date: 2026-11-30. Status: approved direction, written for planning (plan 7,
version 0.7.0).

## Intent

The user wants Bill Pulse consumption in the Home Assistant **Energy
dashboard**: consumption over time, what it costs, and how it compares with
the rest of the house. Electricity and gas, monthly gas included, with costs.
Portals publish data late (Plenitude ~2 days, Octopus gas monthly readings),
so a normal sensor would book consumption on the day we read it; the series
must carry the time the consumption happened.

## Goals

- One **consumption** external statistic per electricity or gas supply that
  has history, written with the time the consumption happened.
- One **cost** external statistic per such supply when a price is known:
  consumption × energy price, energy only (no fixed fees, charges or VAT).
  The user links it in the dashboard with "use a statistic tracking the total
  costs".
- Backfill the history the provider offers, then keep it updated.
- Integration icon (separate small change, see the end).

## Non-goals

- Fixed fees, system charges, VAT, bills as costs in the dashboard (bills stay
  in the card and the "Ultima fattura" sensors). A "real spend" view from
  bills may come later.
- Internet: the Energy dashboard has no place for it.
- Spreading a monthly value over days or hours (that would be an estimate).

## Anti-goals

- Wrong dates (the whole point), double counting after restarts or
  re-imports, a cumulative sum that jumps backwards.
- Cost presented as the bill: README and the statistic name say "energy cost
  (estimate)".
- Hammering the portals to backfill (bounded requests, as Plenitude already
  does for bands).

## What the code and HA give today

- HA 2026.10.4 (`homeassistant.components.recorder.statistics`):
  `async_add_external_statistics(hass, metadata, statistics)`; metadata
  `StatisticMetaData` with `mean_type`, `has_sum`, `name`, `source`,
  `statistic_id` (`<source>:<id>`, entity-id rules), `unit_class`,
  `unit_of_measurement`; rows are hourly (`start` at an hour boundary, `state`,
  `sum`). Verify the same signature in the 2026.11 wheel before planning.
- Energy dashboard (2026.10.4 `energy/sensor.py`): the price-entity cost is
  computed only when the consumption source is an **entity**
  (`valid_entity_id`); for external statistics the cost must come as a
  statistic. Gas price units must end with `/m³` (`energy/validate.py`), and
  gas usage units are m³, ft³, CCF, L, or energy units: "Smc" is not accepted.
- Data per provider:
  - **Plenitude electricity** (active since 2026-10-01): hourly values per day
    (day view), already fetched for the bands; days with missing hours exist
    (2026-10-25: 21 of 25).
  - **Plenitude gas**: monthly values from the year view (Smc). The user has
    none; not tried on a real account.
  - **Octopus gas** (active): cumulative meter readings (m³), fetched as the
    two latest; more can be requested.
  - **Octopus electricity** (closed): measurements; history depth unknown.
  - **NeN** (closed): daily electricity values (`g2`) and monthly gas
    (`pastMonths`, real or estimated).
  - **Dimensione**: no consumption.
- Prices: Octopus gas 0.36 €/Smc (contract), Octopus electricity and NeN
  contract prices, Plenitude none (portal does not show it).

## Approaches considered for cost

1. Price entity applied by the dashboard — **not possible** with external
   statistics (see above).
2. **Cost statistic written by Bill Pulse = consumption × energy price
   (chosen).** Same meaning as approach 1 would have had.
3. Real cost from bills — exact but monthly, late, not aligned to
   consumption; deferred.

## Decisions (user)

- Approach 2 for cost, energy only.
- Price changes apply from now on; first price ever covers the history (see Decisions (controller) for the mechanics).
- Plenitude electricity price: entered by the user in the Bill Pulse options
  (€/kWh). Without it, only consumption is imported.
- Monthly gas is imported (as monthly values, not spread).

## Decisions (controller)

- Statistic ids `bill_pulse:<supply_key>_consumption` and
  `bill_pulse:<supply_key>_cost` (supply keys are already non-personal), with
  the provider name in a readable `name` ("Eni Plenitude Luce – consumi",
  "… – costo energia (stima)").
- Gas statistics in **m³**: Octopus readings are m³; Smc values (Plenitude
  gas) are written as m³ (standard cubic metres ≈ m³; stated in the README).
  Gas price €/Smc used as €/m³.
- Monthly or interval values are written as **one hourly row at the start of
  the interval** (local midnight of its first day): monthly totals are exact
  in month/year views; daily views show the month on its first day. Octopus
  gas intervals between readings start at local midnight of the day after the
  earlier reading (readings are taken at month end; found on real HA, 2026-11-30).
- **Price changes (user, 2026-11-30): from now on.** A new price applies to
  the hours imported after the change; costs already written keep the price
  of their time. Exception: when a supply gets a price for the **first** time
  (the user enters the Plenitude price, or a contract price becomes readable),
  its whole already-imported consumption history is costed with that price
  (the cost series starts then, covering the history). Removing the Plenitude
  price stops the cost series (no new rows; old rows kept). The price used at
  each import is remembered per supply (a small `Store`) so the rule holds
  across restarts.
- Days with missing hours (Plenitude): the hours present are imported, the
  missing ones are left out (no estimate).
- Estimated values (NeN `estimatedConsumption`, `consumption.estimated`): not
  imported.
- Backfill limits: Plenitude from the supply start, at most 13 months, with
  the existing ≤ 3 concurrent day requests, spread over update cycles (e.g.
  at most ~31 day requests per cycle) so a first start does not send hundreds
  of requests; other providers: whatever their existing calls return plus at
  most one extra request per supply per cycle.
- **Only final periods are imported, once** (no re-checking of written
  periods): a Plenitude day when it is at least 3 days old (data come ~2 days
  late); a month only when it is closed and real (not estimated); an Octopus
  gas interval between two actual readings. Hours still missing in an
  imported day stay missing. *(Controller's call: keeps the request budget
  fixed and the sums append-only.)*
- Continuity: before writing, read the last stored row
  (`get_last_statistics`) and continue `sum` from it; rows are only appended.
- Statistic ids: supply keys contain `-` and provider ids, while HA accepts
  only `[a-z0-9_]` after `bill_pulse:`; ids are normalised stably (lower case,
  other characters → `_`). *(Controller's call.)*
- Excluded supply or removed entry: statistics are **kept** (the user's
  history); an excluded supply stops updating and, if included again,
  continues from its last row. The user can delete them from Developer tools →
  Statistics. *(Controller's call.)*
- Closed supplies: import their available history once; no cost if no price.

## Where things live

- `models.py`: a provider-independent reading type (start datetime, value,
  unit, granularity).
- `Provider`: an optional history method returning readings after a given
  time; default "not supported".
- `statistics.py` (new): metadata, conversion of readings to cumulative
  hourly rows, cost rows, continuity with the recorder, all pure where
  possible and tested without HA where possible.
- Coordinator: after a successful update, schedule the statistics import
  without failing the update if it fails (block-like confinement; log
  without values).
- Options flow: Plenitude electricity price (€/kWh, optional) per entry.

## Testing

- Pure tests for row building (hour alignment, DST days, sums, monthly rows,
  missing hours, re-import from a corrected hour).
- HA tests with the recorder fixture: metadata valid, rows written, restart
  continuity, no double counting, energy dashboard validation accepts the
  statistics (units m³ / kWh, EUR cost).
- Request budget test for the Plenitude backfill.

## Left to the builder

- Exact history calls per provider (within the limits above) and their
  fixtures.
- How the import is scheduled relative to the coordinator (task after
  refresh is fine).
- Naming of options keys and translations.

## Integration icon (separate small change)

HA 2026.10.4 serves custom-integration brand images from
`custom_components/<domain>/brand/` (`icon.png`, `icon@2x.png`,
`dark_icon.png`, …; `components/brands`). Bill Pulse gets a generic icon (no
provider logos): 2–3 variants on the design canvas, the user picks one, then
PNGs at 256 and 512 px (and dark variants if needed). Verified in the source;
the effect on the Integrations page is checked on real HA.

## Open, to learn on real HA

- Octopus and NeN history depth.
- Whether the dashboard shows monthly rows as expected in day/week views.
