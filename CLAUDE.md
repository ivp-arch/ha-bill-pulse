# CLAUDE.md

Guidance for AI coding agents (and humans) working on **Bill Pulse**, a Home
Assistant custom integration that reads electricity, gas and internet data (last
consumption, contract, last bill, next bill) from Italian providers' customer
areas.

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
npm ci && npm test                     # card tests (Node 22, Playwright 1.63.0)
```

Card tests drive Chromium through Playwright (pinned 1.63.0); in CI the browser
is installed with `npx playwright install --with-deps chromium`.

The suite runs against `pytest-homeassistant-custom-component` (pins a Home
Assistant release). No network: NeN is mocked with `aioclient_mock` and a fake
Cognito (`tests/nen_helpers.py`, anonymous fixtures in `tests/fixtures/nen/`);
Octopus is mocked the same way (`tests/octopus_helpers.py`, anonymous fixtures
in `tests/fixtures/octopus/`), and so is Plenitude (`tests/plenitude_helpers.py`,
anonymous fixtures in `tests/fixtures/plenitude/`) and Dimensione
(`tests/dimensione_helpers.py`, anonymous fixtures in `tests/fixtures/dimensione/`).

## Layout

| Path | Role |
|---|---|
| `custom_components/bill_pulse/providers/base.py` | `Provider` interface and errors |
| `custom_components/bill_pulse/providers/<name>.py` | One adapter per provider (`nen.py`, `octopus.py`, `plenitude.py` and `dimensione.py`) |
| `custom_components/bill_pulse/providers/plenitude_api.py` | Plenitude portal client (Gigya sign-in chain, headers, service calls) |
| `custom_components/bill_pulse/providers/dimensione_api.py` | Dimensione portal client (password and one-time-code login, session cookies, Inertia page reads) |
| `custom_components/bill_pulse/providers/arera_bands.py` | ARERA F1/F2/F3 calendar (holidays, clock changes), standard library only |
| `custom_components/bill_pulse/providers/__init__.py` | `PROVIDERS` registry |
| `custom_components/bill_pulse/models.py` | Provider-independent dataclasses, standard library only |
| `custom_components/bill_pulse/contract.py` | Pure functions building the attribute contract |
| `custom_components/bill_pulse/coordinator.py` | One coordinator per account; fetches blocks independently |
| `custom_components/bill_pulse/statistics.py` | Energy dashboard external statistics: pure row building plus the importer (price rules, Store, recorder continuity) and the reimport from a day (read all, then write; later sums recomputed) |
| `custom_components/bill_pulse/services.py` | `reimport_statistics` action (registered in `async_setup`, fields in `services.yaml`, texts in `strings.json`) |
| `custom_components/bill_pulse/brand/` | Integration icon (`icon.png`, `icon@2x.png`), served by Home Assistant |
| `custom_components/bill_pulse/sensor.py` | Summary sensor + value sensors per supply |
| `custom_components/bill_pulse/config_flow.py` | Provider choice, credentials, reauth, options |
| `custom_components/bill_pulse/diagnostics.py` | Redacted diagnostics |
| `custom_components/bill_pulse/frontend.py` | Serves the card and registers the dashboard resource |
| `custom_components/bill_pulse/www/bill-pulse-card.js` | The Lovelace card: single file, no bundled dependencies (uses HA's Lit) |
| `tests/card/` | Card tests: `harness.mjs` (Chromium + HA stand-ins), `*.test.mjs`, fixtures in `fixtures/` generated by `fixtures/generate.py` from the contract code (regenerate, never hand-edit) |
| `package.json` | Node dev dependencies for the card tests only |
| `docs/attributes-contract.md` | **The** contract with the Lovelace card |

## Invariants (do not break without asking)

- **Integration owns data, the card only presents.** Anything a card shows is a
  documented attribute in `docs/attributes-contract.md` first.
- **The card computes nothing.** It formats, orders and counts rows; every
  value comes from an attribute. Date-only strings are parsed by splitting, not
  with `Date`. Colours only through `--bp-*` variables derived from the HA theme (public: a value set outside the card wins; rules read the private `--_bp-*` copies, defined as `--_bp-x: var(--bp-x, <default>)`);
  contrast is validated against HA's real default themes (frontend 20261028.4)
  in `tests/card/style.test.mjs`.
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
- **Statistics**: only final periods, imported once, appended (never rewritten); errors never fail the update.
- **Credentials** live in `entry.data` and therefore in HA backups. Each provider
  decides what is stored (`stored_credentials()`); never store a password the
  provider does not need.
- **Reauth does not reload directly.** The config flow only updates the entry;
  the update listener in `__init__.py` reloads it (the flow reloads itself only
  when nothing changed or no listener is registered).

## Adding a provider

1. Subclass `Provider` in `providers/<key>.py`: set `KEY`, `NAME`,
   `AUTH_FIELDS`, `POLL_INTERVAL`; map responses to `models.py`; raise
   `BlockNotSupported` for blocks the provider does not offer.
2. Register it in `PROVIDERS`.
3. Add anonymous fixtures and tests mirroring `tests/test_provider_nen.py`
   (dirty numbers, 401/re-login, rejected credentials vs network errors).
4. If the provider rotates tokens, override `stored_credentials()` (return only
   what must persist, no unneeded passwords) and call `on_credentials_update`
   with the new dict when they change.
5. If the provider needs portal cookies, set `OWN_SESSION = True` so it gets its
   own aiohttp session instead of the shared one (Plenitude does).
6. Build supply keys as `{utility}-{provider id}` (`{utility}-{assetId}` for
   Plenitude) so two supplies of the same utility never collide.
7. If the login needs a one-time code, set `OTP = True` and implement
   `async_start_login()` (sends the code) and `async_complete_login(code)`
   (returns the account id). Raise `OtpRejected` when the code is wrong and
   `OtpExpired` when the step is over, so the flow can ask again or restart.
   The flow holds the password only in memory, for the duration of the flow;
   `stored_credentials()` returns only the email and what the session needs
   (Dimensione: the two session cookies and the sign-in time). When the session
   is refused, raise `ProviderAuthError`: reauth asks for the password and a new code.
8. Optionally implement `async_fetch_history(supply, after)` to feed the Energy dashboard statistics: return `Reading`s of final periods after `after` (default raises `BlockNotSupported`); bound the requests per update. If the contract can be read while its price cannot, return the contract with `unit_price=None` and override `price_readable(supply)` to return `False` for that supply in the current update (default `True`): otherwise the importer takes `None` as a removed price and stops the cost.
9. If the provider caches results that never change (Plenitude: closed months), override `cache_state()` (JSON-serialisable, never credentials or provider ids beyond supply keys) and `restore_cache(state)` (ignore what cannot be read): the integration keeps it in `.storage/bill_pulse.cache.<entry_id>` across restarts.
10. Add any new credential field labels to `strings.json` and both translations.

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

`pytest` and `npm test` green; `CARD_VERSION` in the card equals the manifest
version; `strings.json` equals `translations/it.json`; manifest version,
`CHANGELOG.md` and tag aligned; tried on a real Home Assistant before tagging.
