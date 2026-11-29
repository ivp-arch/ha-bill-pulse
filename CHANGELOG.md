# Changelog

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
