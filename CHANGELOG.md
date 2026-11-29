# Changelog

## 0.2.0 (unreleased)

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
