# CLAUDE.md

Guidance for AI coding agents (and humans) working on **Bill Pulse**, a Home
Assistant custom integration that reads electricity and gas data (last
consumption, contract, last bill) from Italian energy providers' customer areas.

## Working principles

Adapted from the Karpathy-inspired guidelines
(https://github.com/multica-ai/andrej-karpathy-skills), derived from Andrej
Karpathy's observations on LLM coding pitfalls. They bias toward caution over
speed; for trivial tasks, use judgment.

### 1. Think before coding

Don't assume. Don't hide confusion. Surface tradeoffs.

- State your assumptions explicitly. If uncertain, ask.
- If a request has several interpretations, present them; don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- Never invent Home Assistant APIs. If you are not sure a method, selector,
  translation key or icon exists in the pinned HA version, check the HA source
  in the test environment first (see `tests/test_ha_api.py` for the pattern).

### 2. Simplicity first

Minimum code that solves the problem. Nothing speculative.

- No features, options or abstractions beyond what was asked.
- No error handling for impossible scenarios (but provider responses are
  untrusted input: see the invariants below).
- If you write 200 lines and it could be 50, rewrite it.

### 3. Surgical changes

Touch only what you must. Clean up only your own mess.

- Don't "improve" adjacent code, comments or formatting; match existing style.
- Remove imports or helpers that *your* change made unused; mention other dead
  code instead of deleting it.
- Every changed line should trace directly to the request.

### 4. Goal-driven execution

Define success criteria. Loop until verified.

- Turn tasks into tests: a bug fix starts with a test that reproduces it; a new
  behavior starts with a failing test. Watch it fail, then make it pass.
- For multi-step work, state a short plan with a check for each step.
- "Done" means the full suite passed in this session. Say what you verified
  (tests run, real HA tried) versus what you only read in the code.

## Commands

```bash
pip install -r requirements_test.txt   # Python 3.14
pytest -q                              # full suite, must stay green
```

The suite runs against `pytest-homeassistant-custom-component` (pins a Home
Assistant release). No network: NeN is mocked with `aioclient_mock` and a fake
Cognito (`tests/nen_helpers.py`, anonymous fixtures in `tests/fixtures/nen/`).

## Layout

| Path | Role |
|---|---|
| `custom_components/bill_pulse/providers/base.py` | `Provider` interface and errors |
| `custom_components/bill_pulse/providers/<name>.py` | One adapter per provider (only `nen.py` today) |
| `custom_components/bill_pulse/providers/__init__.py` | `PROVIDERS` registry |
| `custom_components/bill_pulse/models.py` | Provider-independent dataclasses, standard library only |
| `custom_components/bill_pulse/contract.py` | Pure functions building the attribute contract |
| `custom_components/bill_pulse/coordinator.py` | One coordinator per account; fetches blocks independently |
| `custom_components/bill_pulse/sensor.py` | Summary sensor + value sensors per supply |
| `custom_components/bill_pulse/config_flow.py` | Provider choice, credentials, reauth, options |
| `custom_components/bill_pulse/diagnostics.py` | Redacted diagnostics |
| `docs/attributes-contract.md` | **The** contract with the Lovelace card |

## Invariants (do not break without asking)

- **Integration owns data, the card only presents.** Anything a card shows is a
  documented attribute in `docs/attributes-contract.md` first.
- **Contract versioning.** Bump `contract_version` only for breaking changes
  (rename, removal, change of meaning). New attributes or enum values are
  additive and keep the version. Update the doc in the same change.
- **No personal data out.** Address, POD/PDR, holder name, email, contract and
  invoice numbers, credentials and tokens never appear in attributes, states,
  logs or diagnostics. Provider ids live only in `Supply.private_ref`. Log
  messages never include exception text from providers (it may contain ids).
  `tests/test_sensor.py::test_no_pii_in_any_attribute_or_state` guards this.
- **`null` vs `0`.** A field the provider does not give is `None`; `0` is a real
  value. Nothing is estimated by us; provider estimates are flagged
  (`consumption.estimated`).
- **Errors.** `ProviderAuthError` only when the provider rejects the credentials
  (it starts HA reauth). Everything else (network, timeout, HTTP errors,
  unexpected response shapes) is transient: it fails only that block, which
  keeps its last good value.
- **Blocks are independent.** Consumption, contract and bill are fetched
  separately; an update fails only if every supported block of every *active*
  supply fails.
- **Credentials** live in `entry.data` and therefore in HA backups.

## Adding a provider

1. Subclass `Provider` in `providers/<key>.py`: set `KEY`, `NAME`,
   `AUTH_FIELDS`, `POLL_INTERVAL`; map responses to `models.py`; raise
   `BlockNotSupported` for blocks the provider does not offer.
2. Register it in `PROVIDERS`.
3. Add anonymous fixtures and tests mirroring `tests/test_provider_nen.py`
   (dirty numbers, 401/re-login, rejected credentials vs network errors).
4. Add any new credential field labels to `strings.json` and both translations.

## Conventions

- **English everywhere in the repo:** identifiers, comments, docstrings, docs,
  commit messages, test names. The only Italian text is the user interface in
  `strings.json` (= `translations/it.json`); `translations/en.json` has the same
  keys. Device names come from the `device` translations.
- `manifest.json`: `domain` and `name` first, other keys alphabetical; version
  bumped together with the git tag and `CHANGELOG.md`.
- Conventional commits (`feat:`, `fix:`, `test:`, `docs:`, `chore:`).
- Unofficial provider APIs: keep login and endpoint details inside the adapter,
  credit reused code in `NOTICE`.

## Release checklist

`pytest` green; `strings.json` equals `translations/it.json`; manifest version,
`CHANGELOG.md` and tag aligned; tried on a real Home Assistant before tagging.
