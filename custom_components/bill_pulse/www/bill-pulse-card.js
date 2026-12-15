// Home Assistant may load the resource before the Lovelace panel is defined (e.g. a
// page opened outside a dashboard): wait for it. Needs the resource as a JavaScript module.
await customElements.whenDefined("ha-panel-lovelace");
const LitElement = Object.getPrototypeOf(customElements.get("ha-panel-lovelace"));
const html = LitElement.prototype.html;
const css = LitElement.prototype.css;

const CARD_VERSION = "0.10.0";

const MONTHS_SHORT = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"];
const MONTHS_LONG = [
  "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
  "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
];
const UTILITY_NAME = { electricity: "Luce", gas: "Gas", internet: "Internet" };
const UTILITY_ORDER = { electricity: 0, gas: 1, internet: 2 };
const DASH = "—";
const EXPANDABLE = new Set(["normal", "closed"]);
const STATUS_TEXT = { paid: "Pagata", unpaid: "Da pagare", overdue: "Scaduta", scheduled: "In addebito" };
const BLOCKS = [
  ["consumption", "Consumi"],
  ["contract", "Contratto"],
  ["bill", "Fattura"],
];

const TEXT = {
  defaultTitle: "Casa",
  empty: "Nessuna fornitura di Bill Pulse. Aggiungi l'integrazione o scegli le entità.",
  noActive: "Nessuna fornitura attiva. Attiva «Mostra forniture chiuse» nelle opzioni della card.",
  noConsumption: "Consumi non disponibili",
  authExpired: "Accesso scaduto: dati non aggiornati",
  authHint: "Reinserisci le credenziali da Impostazioni → Dispositivi e servizi.",
  closedPill: "Chiusa",
  closedSupply: "fornitura chiusa",
  unavailable: "Non disponibile",
};

// Numbers are formatted only; the card never computes with them.
const MONEY = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const PRICE = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 0, maximumFractionDigits: 4 });
const AMOUNT = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 0, maximumFractionDigits: 2 });

// tou_share has one decimal; shown as a whole percentage ("42%"), as in the mockup.
const SHARE = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 0 });
const BANDS = ["F1", "F2", "F3"];

const CAP = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 0, maximumFractionDigits: 2, useGrouping: "always" });

/** Unit of unit_price and annual_cap: the contract's own, else the consumption's; null when neither is given. */
const priceUnit = (a) => a.contract?.unit ?? a.consumption?.unit ?? null;
/** "0,4265 €/kWh", or "0,4265 €" without a unit. */
const priceText = (value, unit) => `${PRICE.format(value)} €${unit ? `/${unit}` : ""}`;

/** State objects from hass.states carry entity_id in HA; make sure of it. */
const withId = (s, id) => (s ? { ...s, entity_id: s.entity_id ?? id } : s);
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/** Splits "YYYY-MM", "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM" without using Date (no timezone shifts). */
function parseIso(value) {
  const m = /^(\d{4})-(\d{2})(?:-(\d{2})(?:T(\d{2}):(\d{2}))?)?$/.exec(typeof value === "string" ? value : "");
  if (!m) return null;
  const [, y, mo, d, h, mi] = m;
  if (Number(mo) < 1 || Number(mo) > 12) return null;
  return { year: Number(y), month: Number(mo), day: d ? Number(d) : null, hour: h, minute: mi };
}

/** "3 dic" (no leading zero), or null when the string is not a date. */
function formatDay(value) {
  const p = parseIso(value);
  return p && p.day ? `${p.day} ${MONTHS_SHORT[p.month - 1]}` : null;
}

/** "13 nov, 08:10" for an ISO datetime, in the given IANA time zone (no ICU month names). */
function formatDateTime(value, timeZone) {
  const t = typeof value === "string" ? Date.parse(value) : NaN;
  if (Number.isNaN(t)) return null;
  const options = { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  let parts;
  try {
    parts = new Intl.DateTimeFormat("en-GB", { ...options, timeZone }).formatToParts(t);
  } catch {
    parts = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: "UTC" }).formatToParts(t);
  }
  const get = (type) => parts.find((p) => p.type === type)?.value ?? "";
  return `${Number(get("day"))} ${MONTHS_SHORT[Number(get("month")) - 1]}, ${get("hour")}:${get("minute")}`;
}

/** "11 nov" for an ISO datetime in the given time zone. */
function formatDateTimeDay(value, timeZone) {
  const text = formatDateTime(value, timeZone);
  return text ? text.split(",")[0] : null;
}

const ICONS = {
  lock: html`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"></rect><path d="M8 11V8a4 4 0 0 1 8 0v3"></path></svg>`,
  warning: html`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><line x1="12" y1="8" x2="12" y2="13"></line><line x1="12" y1="16.5" x2="12" y2="16.6"></line></svg>`,
  warningSmall: html`<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><line x1="12" y1="8" x2="12" y2="13"></line><line x1="12" y1="16.5" x2="12" y2="16.6"></line></svg>`,
  electricity: html`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18h6"></path><path d="M10 21h4"></path><path d="M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z"></path></svg>`,
  gas: html`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3c1 3.5 5 5.5 5 10a5 5 0 0 1-10 0c0-2.2 1-3.8 2.2-5 .2 1.6.9 2.6 1.8 3.2C11 8.6 11.3 5.6 12 3z"></path><path d="M12 21a2.2 2.2 0 0 1-2.2-2.2c0-1.4 1.2-2.2 2.2-3.6 1 1.4 2.2 2.2 2.2 3.6A2.2 2.2 0 0 1 12 21z"></path></svg>`,
  internet: html`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4.5 10.5a11 11 0 0 1 15 0"></path><path d="M7.5 13.5a6.5 6.5 0 0 1 9 0"></path><circle cx="12" cy="16.5" r="1"></circle><rect x="3" y="19" width="18" height="2.5" rx="1.2"></rect></svg>`,
};
const CHEVRON = html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"></polyline></svg>`;

/** Shared by setConfig and the visual editor; throwing disables the editor for YAML it cannot represent. */
function assertBillPulseConfig(config) {
  const { entities, title, show_closed: showClosed } = config ?? {};
  if (entities !== undefined && !(Array.isArray(entities) && entities.every((e) => typeof e === "string"))) {
    throw new Error("entities must be a list of entity ids");
  }
  if (title != null && typeof title !== "string") throw new Error("title must be a string");
  if (showClosed !== undefined && typeof showClosed !== "boolean") throw new Error("show_closed must be true or false");
}

class BillPulseCard extends LitElement {
  static properties = {
    hass: { attribute: false },
    _config: { state: true },
    _openId: { state: true },
    dark: { reflect: true, type: Boolean },
  };

  // Colours only through --bp-* variables (rules never read HA variables directly).
  // Every --bp-* is public: a value set outside the card (card_mod, a wrapping ha-card)
  // wins; otherwise the default below applies. Rules read the private --_bp-* copies.
  // Text, surfaces, dividers and link point at the Home Assistant theme; status tones are mixed
  // 50% toward the text colour (as in the Subscription Tracker) so they keep contrast in any
  // theme. Utility colours are fixed per theme (light / dark chosen from hass.themes.darkMode).
  static styles = css`
    :host {
      display: block;
    }
    /* On ha-card, not :host: card_mod usually styles ha-card, and an outside value
       must reach these copies wherever it is set (host, ancestor or ha-card). */
    ha-card {
      --_bp-text: var(--bp-text, var(--primary-text-color));
      --_bp-muted: var(--bp-muted, var(--secondary-text-color));
      --_bp-divider: var(--bp-divider, var(--divider-color));
      --_bp-surface: var(--bp-surface, var(--secondary-background-color));
      --_bp-card: var(--bp-card, var(--ha-card-background, var(--card-background-color, transparent)));
      --_bp-link: var(--bp-link, color-mix(in srgb, var(--primary-color, #009ac7) 50%, var(--_bp-text)));
      --_bp-ok: var(--bp-ok, color-mix(in srgb, var(--success-color, #43a047) 50%, var(--_bp-text)));
      --_bp-ok-bg: var(--bp-ok-bg, color-mix(in srgb, var(--success-color, #43a047) 16%, transparent));
      /* Light: 40% (not the mockup's 50%) so the 12px pill keeps >= 4.5:1 on its tint over
         the open-row surface of HA's default light theme. */
      --_bp-warn: var(--bp-warn, color-mix(in srgb, var(--warning-color, #ffa600) 40%, var(--_bp-text)));
      --_bp-warn-bg: var(--bp-warn-bg, color-mix(in srgb, var(--warning-color, #ffa600) 16%, transparent));
      --_bp-error: var(--bp-error, color-mix(in srgb, var(--error-color, #db4437) 50%, var(--_bp-text)));
      --_bp-error-bg: var(--bp-error-bg, color-mix(in srgb, var(--error-color, #db4437) 14%, transparent));
      --_bp-neutral-bg: var(--bp-neutral-bg, color-mix(in srgb, var(--_bp-text) 6%, transparent));
      --_bp-electric-fg: var(--bp-electric-fg, #4f46e5);
      --_bp-electric-bg: var(--bp-electric-bg, rgba(99, 102, 241, 0.14));
      --_bp-gas-fg: var(--bp-gas-fg, #12658a);
      --_bp-gas-bg: var(--bp-gas-bg, rgba(3, 169, 244, 0.12));
      --_bp-internet-fg: var(--bp-internet-fg, #0f6b5a);
      --_bp-internet-bg: var(--bp-internet-bg, rgba(20, 184, 166, 0.14));
    }
    :host([dark]) ha-card {
      --_bp-warn: var(--bp-warn, color-mix(in srgb, var(--warning-color, #ffa600) 50%, var(--_bp-text)));
      --_bp-ok-bg: var(--bp-ok-bg, color-mix(in srgb, var(--success-color, #43a047) 18%, transparent));
      --_bp-warn-bg: var(--bp-warn-bg, color-mix(in srgb, var(--warning-color, #ffa600) 18%, transparent));
      --_bp-error-bg: var(--bp-error-bg, color-mix(in srgb, var(--error-color, #db4437) 20%, transparent));
      --_bp-neutral-bg: var(--bp-neutral-bg, color-mix(in srgb, var(--_bp-text) 8%, transparent));
      --_bp-electric-fg: var(--bp-electric-fg, #a5b4fc);
      --_bp-electric-bg: var(--bp-electric-bg, rgba(129, 140, 248, 0.2));
      --_bp-gas-fg: var(--bp-gas-fg, #72c5ea);
      --_bp-gas-bg: var(--bp-gas-bg, rgba(3, 169, 244, 0.16));
      --_bp-internet-fg: var(--bp-internet-fg, #6fd6c0);
      --_bp-internet-bg: var(--bp-internet-bg, rgba(45, 212, 191, 0.18));
    }
    ha-card {
      color: var(--_bp-text);
      overflow: hidden;
    }
    .header {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      padding: 16px 16px 10px;
    }
    .title {
      margin: 0;
      font-size: 22px;
      font-weight: 400;
      line-height: 1.2;
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .count {
      font-size: 13px;
      color: var(--_bp-muted);
    }
    .empty {
      padding: 8px 16px 16px;
      color: var(--_bp-muted);
    }
    .rows {
      list-style: none;
      display: flex;
      flex-direction: column;
      gap: 9px;
      margin: 0;
      padding: 5px 8px 12px;
    }
    /* Divider above every supply, 4px away from the rounded row (mockup). Drawn outside the li
       so the open row's background never covers it. */
    .rows > li {
      position: relative;
      border-radius: 10px;
    }
    .rows > li::before {
      content: "";
      position: absolute;
      top: -5px;
      left: 0;
      right: 0;
      border-top: 1px solid var(--_bp-divider);
    }
    .rows > li.open {
      background: var(--_bp-surface);
    }
    .row {
      display: grid;
      grid-template-columns: 40px minmax(0, 1fr) auto auto;
      align-items: center;
      column-gap: 12px;
      box-sizing: border-box;
      width: 100%;
      min-height: 72px;
      padding: 10px 8px;
      margin: 0;
      border: 0;
      border-radius: 10px;
      background: none;
      color: inherit;
      font: inherit;
      text-align: start;
    }
    button.row {
      cursor: pointer;
    }
    button.row:focus-visible,
    button.more:focus-visible {
      outline: 2px solid var(--_bp-link);
      outline-offset: 2px;
    }
    button.row:focus-visible {
      outline-offset: -2px;
    }
    .tile {
      display: grid;
      place-items: center;
      width: 40px;
      height: 40px;
      border-radius: 10px;
      background: var(--_bp-neutral-bg);
      color: var(--_bp-muted);
    }
    .tile.electricity {
      background: var(--_bp-electric-bg);
      color: var(--_bp-electric-fg);
    }
    .tile.gas {
      background: var(--_bp-gas-bg);
      color: var(--_bp-gas-fg);
    }
    .tile.internet {
      background: var(--_bp-internet-bg);
      color: var(--_bp-internet-fg);
    }
    .tile.error {
      background: var(--_bp-error-bg);
      color: var(--_bp-error);
    }
    .main {
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 3px;
      overflow-wrap: anywhere;
    }
    .name-line {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    .name {
      font-size: 16px;
      font-weight: 500;
    }
    .pill {
      font-size: 12px;
      font-weight: 500;
      padding: 2px 8px;
      border-radius: 99px;
      background: var(--_bp-neutral-bg);
      color: var(--_bp-muted);
    }
    .pill.paid {
      background: var(--_bp-ok-bg);
      color: var(--_bp-ok);
    }
    .pill.unpaid {
      background: var(--_bp-warn-bg);
      color: var(--_bp-warn);
    }
    .pill.overdue {
      background: var(--_bp-error-bg);
      color: var(--_bp-error);
    }
    /* Neutral background like "Chiusa", but the main text colour: the muted one
       falls under 4.5:1 on an open row. */
    .pill.scheduled {
      color: var(--_bp-text);
    }
    .provider {
      font-size: 13px;
      color: var(--_bp-muted);
    }
    .consumption,
    .next-line {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 13px;
      color: var(--_bp-text);
    }
    .consumption.missing {
      color: var(--_bp-warn);
    }
    .consumption svg {
      flex: none;
    }
    .cost {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 3px;
      text-align: end;
    }
    .cost-value {
      font-size: 16px;
      font-weight: 500;
      white-space: nowrap;
    }
    .cost-meta,
    .kpi-label,
    .section-title {
      font-size: 11px;
      font-weight: 400;
      letter-spacing: 0.06em;
      color: var(--_bp-muted);
    }
    .chevron {
      display: grid;
      place-items: center;
      color: var(--_bp-muted);
    }
    .chevron svg {
      transition: transform 0.15s ease;
    }
    button.row[aria-expanded="true"] .chevron svg {
      transform: rotate(180deg);
    }
    @media (prefers-reduced-motion: reduce) {
      .chevron svg {
        transition: none;
      }
    }
    .panel {
      padding: 4px 10px 14px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    .kpis {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
    }
    .kpi {
      display: flex;
      flex-direction: column;
      /* Short labels fit one line at 368px; a wrapped one still keeps the values aligned. */
      justify-content: space-between;
      gap: 4px;
      min-width: 0;
      padding: 10px 12px;
      border: 1px solid var(--_bp-divider);
      border-radius: 10px;
      background: var(--_bp-card);
      overflow-wrap: anywhere;
    }
    .kpi-value {
      font-size: 15px;
      font-weight: 500;
    }
    .facts,
    .next-list,
    .updates {
      list-style: none;
      margin: 0;
      padding: 0;
    }
    .facts > li,
    .next-list > li,
    .updates > li {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      font-size: 13px;
    }
    .facts > li,
    .next-list > li {
      padding: 9px 2px;
      border-bottom: 1px solid var(--_bp-divider);
    }
    .updates {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .fact-label,
    .update-label {
      flex: none;
      color: var(--_bp-muted);
    }
    .fact-value,
    .update-value {
      min-width: 0;
      text-align: end;
      overflow-wrap: anywhere;
    }
    .update-value.warn {
      color: var(--_bp-warn);
    }
    .section-title {
      margin: 0 0 6px;
    }
    /* Month in progress (mockup "Luce: mese in corso", variant "sezione"). */
    .to-date-line {
      margin: 0;
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      justify-content: space-between;
      gap: 4px 12px;
      font-size: 13px;
    }
    .to-date-value {
      font-size: 15px;
      font-weight: 500;
      overflow-wrap: anywhere;
    }
    .to-date-note {
      color: var(--_bp-muted);
    }
    /* Time bands, "righe" variant of the mockup: label, thin bar, kWh, share. */
    .band-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      grid-template-columns: auto minmax(0, 1fr) auto auto;
      column-gap: 10px;
      row-gap: 10px;
      font-size: 13px;
    }
    .band {
      display: grid;
      grid-column: 1 / -1;
      grid-template-columns: auto minmax(0, 1fr) auto auto;
      grid-template-columns: subgrid;
      align-items: center;
    }
    .band-label {
      font-weight: 500;
    }
    .band-bar {
      display: block;
      height: 8px;
      border-radius: 4px;
      background: var(--_bp-divider);
      overflow: hidden;
    }
    .band-fill {
      display: block;
      height: 100%;
      border-radius: 4px;
      background: var(--_bp-electric-fg);
    }
    .band-kwh,
    .band-share {
      text-align: end;
      white-space: nowrap;
    }
    .band-share {
      color: var(--_bp-muted);
    }
    button.more {
      align-self: flex-start;
      min-height: 44px;
      padding: 0 16px;
      border: 1px solid var(--_bp-divider);
      border-radius: 22px;
      background: none;
      color: var(--_bp-link);
      font: inherit;
      font-size: 14px;
      font-weight: 500;
      cursor: pointer;
    }
    .row.static {
      grid-template-columns: 40px minmax(0, 1fr) auto;
      padding: 12px 8px;
      min-height: 64px;
    }
    .row.static.auth {
      grid-template-columns: 40px minmax(0, 1fr);
      align-items: start;
      min-height: 72px;
    }
    .muted-name {
      color: var(--_bp-muted);
    }
    .provider-inline {
      font-size: inherit;
      font-weight: 400;
      color: var(--_bp-muted);
    }
    .auth-error {
      font-size: 14px;
      color: var(--_bp-error);
    }
    .auth-hint,
    .closed-text,
    .dash {
      color: var(--_bp-muted);
    }
    .auth-hint,
    .closed-text {
      font-size: 13px;
    }
    .dash {
      font-size: 16px;
    }
  `;

  static getStubConfig() {
    return {};
  }

  // Visual editor (static getConfigForm): HA renders this schema with its own controls.
  static getConfigForm() {
    const labels = { title: "Titolo", entities: "Forniture", show_closed: "Mostra forniture chiuse" };
    const helpers = {
      entities: "Scegli i sensori «Riepilogo». Lascia vuoto per mostrare tutte le forniture.",
      show_closed: "Le forniture chiuse compaiono in fondo, in grigio.",
    };
    return {
      schema: [
        { name: "title", selector: { text: {} } },
        {
          name: "entities",
          selector: { entity: { multiple: true, filter: { domain: "sensor", integration: "bill_pulse", device_class: "enum" } } },
        },
        { name: "show_closed", default: false, selector: { boolean: {} } },
      ],
      computeLabel: (schema) => labels[schema.name],
      computeHelper: (schema) => helpers[schema.name],
      assertConfig: assertBillPulseConfig,
    };
  }

  setConfig(config) {
    assertBillPulseConfig(config);
    this._config = {
      show_closed: false,
      ...config,
      title: config?.title ?? TEXT.defaultTitle, // null (cleared in YAML) means the default
      entities: config?.entities ?? [],
    };
  }

  getCardSize() {
    return 3;
  }

  willUpdate(changed) {
    if (changed.has("hass")) this.dark = this.hass?.themes?.darkMode === true;
  }

  // ---- supply discovery ------------------------------------------------------------------

  /** Entity states to show, in display order (before the show_closed filter). */
  _supplies() {
    const states = this.hass?.states ?? {};
    const explicit = this._config?.entities ?? [];
    if (explicit.length) {
      return explicit.map((id) => withId(states[id], id)).filter((s) => s && this._isSupplyState(s));
    }
    const registry = this.hass?.entities;
    let found;
    if (registry) {
      found = Object.values(registry)
        .filter((e) => e.platform === "bill_pulse" && !e.hidden)
        .map((e) => ({ e, s: withId(states[e.entity_id], e.entity_id) }))
        .filter(({ e, s }) => s && (s.attributes?.contract_version !== undefined || this._isRestoredSummary(e, s)))
        .map(({ s }) => s);
    } else {
      found = Object.entries(states)
        .filter(([id, s]) => id.startsWith("sensor.") && s.attributes?.contract_version !== undefined && s.attributes?.supply_status !== undefined)
        .map(([id, s]) => withId(s, id));
    }
    return this._sorted(found);
  }

  // A summary sensor restored by HA while its entry is not set up (provider down, credentials
  // rejected) has no attributes; value sensors (other translation keys) are not supplies.
  _isRestoredSummary(entry, s) {
    return entry.translation_key === "summary" && (s.state === "unavailable" || s.state === "unknown");
  }

  // Explicit entities: a state without contract_version counts only when HA reports it
  // unavailable and it is not one of the integration's value sensors (the registry tells
  // them apart by translation_key; without a registry entry the entity is kept).
  _isSupplyState(s) {
    if (s.attributes?.contract_version !== undefined) return true;
    if (s.state !== "unavailable" && s.state !== "unknown") return false;
    const entry = this.hass?.entities?.[s.entity_id];
    return !entry || entry.platform !== "bill_pulse" || entry.translation_key === "summary";
  }

  _sorted(list) {
    // Active supplies first, then unavailable entities (no data to order by), then closed ones.
    const rank = (s) => ({ unavailable: 1, closed: 2 })[this._kind(s)] ?? 0;
    const util = (s) => UTILITY_ORDER[s.attributes?.utility] ?? 9;
    return [...list].sort(
      (a, b) =>
        rank(a) - rank(b) ||
        util(a) - util(b) ||
        String(a.attributes?.provider_name ?? "").localeCompare(String(b.attributes?.provider_name ?? "")) ||
        (a.attributes?.supply_index ?? 1) - (b.attributes?.supply_index ?? 1),
    );
  }

  /** "normal" | "closed" | "auth" | "unavailable": how a row is drawn. */
  _kind(s) {
    if (s.attributes?.contract_version === undefined) return "unavailable";
    if (s.state === "closed" || s.attributes.supply_status === "closed") return "closed";
    if (s.state === "auth_required") return "auth";
    return "normal";
  }

  /** Row models for rendering, honouring show_closed. */
  _rows(supplies = this._supplies()) {
    const rows = supplies.map((s) => {
      const a = s.attributes ?? {};
      return {
        entityId: s.entity_id,
        kind: this._kind(s),
        state: s.state,
        attrs: a,
        utility: a.utility,
        name: this._supplyName(s),
        provider: a.provider_name ?? a.provider ?? null,
      };
    });
    return this._config?.show_closed ? rows : rows.filter((r) => r.kind !== "closed");
  }

  _supplyName(s) {
    const a = s.attributes ?? {};
    const base = UTILITY_NAME[a.utility];
    if (s.attributes?.contract_version === undefined) return s.entity_id ?? DASH;
    if (!base) return a.friendly_name ?? s.entity_id ?? DASH;
    return a.supply_index > 1 ? `${base} ${a.supply_index}` : base;
  }

  // ---- formatting (display only) ----------------------------------------------------------

  _consumptionLine(a) {
    const missing = !a.consumption || !isNum(a.consumption.value);
    return missing
      ? html`<span class="consumption missing">${ICONS.warningSmall}<span>${TEXT.noConsumption}</span></span>`
      : html`<span class="consumption">${this._consumptionText(a)}</span>`;
  }

  /** Third line of an internet row: the next bill when its amount is given, else the offer name, else nothing. */
  _internetLine(a) {
    const n = a.next_bill;
    let text = null;
    if (n && isNum(n.amount)) {
      const day = formatDay(n.date);
      text = `Prossima fattura ${MONEY.format(n.amount)} €${day ? ` · ${day}` : ""}`;
    } else if (a.contract?.offer_name) text = String(a.contract.offer_name);
    return text ? html`<span class="next-line">${text}</span>` : "";
  }

  _consumptionText(a) {
    const c = a.consumption;
    if (!c || !isNum(c.value)) return TEXT.noConsumption;
    let text = `${AMOUNT.format(c.value)} ${c.unit ?? ""}`.trim();
    const p = parseIso(c.period);
    if (p) {
      if (c.granularity === "month" && p.day === null) text += ` a ${MONTHS_LONG[p.month - 1]} ${p.year}`;
      else if (c.granularity === "day" && p.day !== null) text += ` il ${p.day} ${MONTHS_SHORT[p.month - 1]}`;
      else if (c.granularity === "hour" && p.hour !== undefined) text += ` alle ${p.hour}:${p.minute} del ${p.day} ${MONTHS_SHORT[p.month - 1]}`;
    }
    return c.estimated ? `${text} (stima)` : text;
  }

  /** { value, meta } for the cost column. */
  _cost(a) {
    const k = a.contract;
    // Internet lines: the monthly fee of the line.
    if (a.utility === "internet") {
      return k && isNum(k.fixed_fee_monthly) ? { value: `${MONEY.format(k.fixed_fee_monthly)} €`, meta: "AL MESE" } : { value: DASH, meta: null };
    }
    if (k && isNum(k.monthly_installment)) return { value: `${MONEY.format(k.monthly_installment)} €`, meta: "RATA MENSILE" };
    if (k && isNum(k.unit_price)) return { value: priceText(k.unit_price, priceUnit(a)), meta: "PREZZO" };
    if (k && k.price_type === "variable") return { value: "Variabile", meta: "PREZZO" };
    return { value: DASH, meta: null };
  }

  /** { tone, text } for the bill pill, or null. */
  _pill(a) {
    const b = a.last_bill;
    if (!b) return null;
    const due = formatDay(b.due_date);
    if (b.status === "paid") return { tone: "paid", text: "Pagata" };
    if (b.status === "unpaid") return { tone: "unpaid", text: due ? `Da pagare · ${due}` : "Da pagare" };
    if (b.status === "overdue") return { tone: "overdue", text: due ? `Scaduta · ${due}` : "Scaduta" };
    // Neutral tone: nothing to do, the debit comes on the due date.
    if (b.status === "scheduled") return { tone: "scheduled", text: due ? `In addebito · ${due}` : "In addebito" };
    return null;
  }

  _countText(rows) {
    // Unavailable entities are rows but not active supplies.
    const closed = rows.filter((r) => r.kind === "closed").length;
    const active = rows.filter((r) => r.kind !== "closed" && r.kind !== "unavailable").length;
    let text = active === 1 ? "1 fornitura attiva" : `${active} forniture attive`;
    if (this._config.show_closed && closed > 0) text += closed === 1 ? " · 1 chiusa" : ` · ${closed} chiuse`;
    return text;
  }

  // ---- rendering --------------------------------------------------------------------------

  render() {
    if (!this._config) return html``;
    const supplies = this._supplies();
    const rows = this._rows(supplies);
    let body;
    if (rows.length) {
      body = html`<ul class="rows">${rows.map((r, n) => html`<li class=${EXPANDABLE.has(r.kind) && r.entityId === this._openId ? "open" : ""}>${this._renderRow(r, n)}</li>`)}</ul>`;
    } else {
      body = html`<div class="empty">${supplies.length ? TEXT.noActive : TEXT.empty}</div>`;
    }
    return html`<ha-card>
      <div class="header">
        <h2 class="title">${this._config.title}</h2>
        ${rows.length ? html`<div class="count">${this._countText(rows)}</div>` : ""}
      </div>
      ${body}
    </ha-card>`;
  }

  _renderRow(row, n) {
    if (row.kind === "normal") return this._renderNormalRow(row, n);
    if (row.kind === "closed") return this._renderClosedRow(row, n);
    return this._renderStaticRow(row);
  }

  _tile(row) {
    return html`<span class="tile ${row.utility ?? ""}">${ICONS[row.utility] ?? ""}</span>`;
  }

  _renderNormalRow(row, n) {
    const a = row.attrs;
    const pill = this._pill(a);
    const cost = this._cost(a);
    const open = row.entityId === this._openId;
    return html`<button type="button" class="row" aria-expanded=${open ? "true" : "false"} aria-controls="bp-panel-${n}" @click=${() => this._toggle(row.entityId)}>
      ${this._tile(row)}
      <span class="main">
        <span class="name-line">
          <span class="name">${row.name}</span>
          ${pill ? html`<span class="pill ${pill.tone}">${pill.text}</span>` : ""}
        </span>
        <span class="provider">${row.provider ?? ""}</span>
        ${a.utility === "internet" ? this._internetLine(a) : this._consumptionLine(a)}
      </span>
      <span class="cost">
        <span class="cost-value">${cost.value}</span>
        ${cost.meta ? html`<span class="cost-meta">${cost.meta}</span>` : ""}
      </span>
      <span class="chevron">${CHEVRON}</span>
    </button>${open ? this._renderPanel(row, n) : ""}`;
  }

  _toggle(entityId) {
    this._openId = this._openId === entityId ? null : entityId;
  }

  _more(entityId) {
    const ev = new Event("hass-more-info", { bubbles: true, composed: true });
    ev.detail = { entityId };
    this.dispatchEvent(ev);
  }

  // ---- detail panel -----------------------------------------------------------------------

  /** Three KPI tiles as [label, value] pairs. */
  _kpis(a) {
    const c = a.consumption;
    const hasValue = c && isNum(c.value);
    const p = hasValue ? parseIso(c.period) : null;
    let label = "CONSUMI";
    if (hasValue && c.granularity === "day") label = "ULTIMO GIORNO";
    else if (hasValue && c.granularity === "hour") label = "ULTIMA ORA";
    else if (hasValue && c.granularity === "month" && p) label = `${MONTHS_SHORT[p.month - 1]} ${p.year}`.toUpperCase();
    const consumption = hasValue ? `${AMOUNT.format(c.value)} ${c.unit ?? ""}`.trim() : DASH;
    const b = a.last_bill;
    const bill = b && isNum(b.amount) ? `${MONEY.format(b.amount)} €` : DASH;
    const due = b && ["unpaid", "overdue", "scheduled"].includes(b.status) ? formatDay(b.due_date) : null;
    const fee = a.contract?.fixed_fee_monthly;
    return [
      // "MESE" in the label keeps the value short enough for one line at 368px.
      a.utility === "internet" ? ["CANONE MESE", isNum(fee) ? `${MONEY.format(fee)} €` : DASH] : [label, consumption],
      ["FATTURA", bill],
      due ? [b.status === "scheduled" ? "ADDEBITO" : "SCADENZA", due] : ["STATO", STATUS_TEXT[b?.status] ?? DASH],
    ];
  }

  /** Contract facts as [label, value]; null values are omitted. */
  _facts(a) {
    const k = a.contract;
    if (!k) return [];
    const unit = priceUnit(a);
    const facts = [];
    if (k.offer_name) facts.push(["Offerta", String(k.offer_name)]);
    const priceLabel = a.utility === "gas" ? "Prezzo gas" : "Prezzo energia";
    if (isNum(k.unit_price)) facts.push([priceLabel, priceText(k.unit_price, unit)]);
    else if (k.price_type === "variable") {
      facts.push([priceLabel, "Variabile"]);
      if (isNum(k.price_spread)) facts.push(["Spread", priceText(k.price_spread, unit)]);
    }
    // For internet lines the fixed fee is the CANONE tile already.
    if (isNum(k.fixed_fee_monthly) && a.utility !== "internet") facts.push(["Quota fissa", `${MONEY.format(k.fixed_fee_monthly)} €/mese`]);
    if (isNum(k.monthly_installment)) facts.push(["Rata mensile", `${MONEY.format(k.monthly_installment)} €`]);
    if (isNum(k.annual_cap)) facts.push(["Tetto annuo", `${CAP.format(k.annual_cap)} ${unit ?? ""}`.trim()]);
    const end = parseIso(k.end_date);
    if (end && end.day) facts.push(["Fine contratto", `${end.day} ${MONTHS_SHORT[end.month - 1]} ${end.year}`]);
    return facts;
  }

  /** Time-band rows [band, kWh text, share text, bar width %], or null unless tou and tou_share give all three bands. */
  _bands(c) {
    const tou = c?.tou;
    const share = c?.tou_share;
    if (!tou || !share || typeof tou !== "object" || typeof share !== "object") return null;
    if (!BANDS.every((k) => isNum(tou[k]) && isNum(share[k]))) return null;
    const unit = c.unit ?? "";
    // The bar shows the given share; clamped only to keep the CSS width valid.
    return BANDS.map((k) => [k, `${AMOUNT.format(tou[k])} ${unit}`.trim(), `${SHARE.format(share[k])}%`, Math.min(100, Math.max(0, share[k]))]);
  }

  /** { title, value, note } of the month in progress, or null unless consumption_to_date is complete. */
  _toDate(a) {
    const t = a.consumption_to_date;
    if (!t || typeof t !== "object" || !isNum(t.value)) return null;
    const p = parseIso(t.period);
    const d = parseIso(t.through);
    if (!p || p.day !== null || !d || !d.day) return null;
    return {
      title: `${MONTHS_LONG[p.month - 1].toUpperCase()} ${p.year} · IN CORSO`,
      value: `${AMOUNT.format(t.value)} ${t.unit ?? ""}`.trim(),
      note: `dati fino al ${d.day} ${MONTHS_SHORT[d.month - 1]}`,
    };
  }

  /** "FASCE · OTTOBRE 2026" for a "YYYY-MM" period, else "FASCE". */
  _bandsTitle(c) {
    const p = parseIso(c.period);
    return p && p.day === null ? `FASCE · ${MONTHS_LONG[p.month - 1].toUpperCase()} ${p.year}` : "FASCE";
  }

  /** [label, value] rows of the PROSSIMA FATTURA section, or null unless next_bill gives the amount. */
  _nextBill(a) {
    const n = a.next_bill;
    if (!n || !isNum(n.amount)) return null;
    const day = formatDay(n.date);
    return [["Importo", `${MONEY.format(n.amount)} €`], ...(day ? [["Data", day]] : [])];
  }

  /** { text, warn } for the "last update" line of one data block. */
  _blockUpdate(block) {
    const tz = this.hass?.config?.time_zone;
    switch (block?.status) {
      case "ok":
        return { text: formatDateTime(block.updated_at, tz) ?? DASH, warn: false };
      case "error": {
        const day = formatDateTimeDay(block.updated_at, tz);
        return { text: day ? `Non disponibili · ultimo dato ${day}` : "Non disponibili", warn: true };
      }
      case "unsupported":
        return { text: "Non fornito", warn: false };
      case "pending":
        return { text: "In attesa", warn: false };
      default:
        return { text: DASH, warn: false };
    }
  }

  _renderPanel(row, n) {
    const a = row.attrs;
    const facts = this._facts(a);
    const bands = this._bands(a.consumption);
    const toDate = this._toDate(a);
    const next = this._nextBill(a);
    const blocks = a.blocks;
    // Internet lines have no consumption block (unsupported): its line is hidden, not "Non fornito".
    // Energy keeps 'Non fornito' (no real energy provider reports unsupported today); internet hides it per spec.
    const shown = BLOCKS.filter(([key]) => !(a.utility === "internet" && blocks?.[key]?.status === "unsupported"));
    return html`<div class="panel" id="bp-panel-${n}">
      <div class="kpis">
        ${this._kpis(a).map(
          ([label, value]) => html`<div class="kpi"><span class="kpi-label">${label}</span><span class="kpi-value">${value}</span></div>`,
        )}
      </div>
      ${toDate
        ? html`<div class="to-date">
            <h3 class="section-title">${toDate.title}</h3>
            <p class="to-date-line"><span class="to-date-value">${toDate.value}</span><span class="to-date-note">${toDate.note}</span></p>
          </div>`
        : ""}
      ${bands
        ? html`<div class="bands">
            <h3 class="section-title">${this._bandsTitle(a.consumption)}</h3>
            <ul class="band-list">
              ${bands.map(
                ([k, kwh, share, width]) => html`<li class="band">
                  <span class="band-label">${k}</span>
                  <span class="band-bar" aria-hidden="true"><span class="band-fill" style="width: ${width}%"></span></span>
                  <span class="band-kwh">${kwh}</span>
                  <span class="band-share">${share}</span>
                </li>`,
              )}
            </ul>
          </div>`
        : ""}
      ${next
        ? html`<div class="next-bill">
            <h3 class="section-title">PROSSIMA FATTURA</h3>
            <ul class="next-list">
              ${next.map(([l, v]) => html`<li class="next-item"><span class="fact-label">${l}</span><span class="fact-value">${v}</span></li>`)}
            </ul>
          </div>`
        : ""}
      ${facts.length
        ? html`<ul class="facts">
            ${facts.map(([l, v]) => html`<li class="fact"><span class="fact-label">${l}</span><span class="fact-value">${v}</span></li>`)}
          </ul>`
        : ""}
      ${blocks && typeof blocks === "object"
        ? html`<div>
            <h3 class="section-title">ULTIMO AGGIORNAMENTO</h3>
            <ul class="updates">
              ${shown.map(([key, label]) => {
                const u = this._blockUpdate(blocks[key]);
                return html`<li class="update"><span class="update-label">${label}</span><span class="update-value ${u.warn ? "warn" : ""}">${u.text}</span></li>`;
              })}
            </ul>
          </div>`
        : ""}
      <button type="button" class="more" @click=${() => this._more(row.entityId)}>Dettagli entità</button>
    </div>`;
  }

  // ---- static rows (auth, unavailable: never buttons, never expandable) --------------------------------------

  _renderStaticRow(row) {
    if (row.kind === "auth") return this._renderAuthRow(row);
    return this._renderUnavailableRow(row);
  }

  _renderAuthRow(row) {
    return html`<div class="row static auth">
      <span class="tile error">${ICONS.lock}</span>
      <span class="main">
        <span class="name">${row.name}${row.provider ? html` · <span class="provider provider-inline">${row.provider}</span>` : ""}</span>
        <span class="auth-error">${TEXT.authExpired}</span>
        <span class="auth-hint">${TEXT.authHint}</span>
      </span>
    </div>`;
  }

  /** "contratto terminato il 1 dic 2025" or "fornitura chiusa". */
  _closedText(a) {
    const end = parseIso(a.contract?.end_date);
    if (end && end.day) return `contratto terminato il ${end.day} ${MONTHS_SHORT[end.month - 1]} ${end.year}`;
    return TEXT.closedSupply;
  }

  // Closed supply: muted, at the bottom, but expandable like an active one (the provider may
  // still report its contract, last bill and last consumption).
  _renderClosedRow(row, n) {
    const first = [row.provider, this._closedText(row.attrs)].filter(Boolean).join(" · ");
    const open = row.entityId === this._openId;
    return html`<button type="button" class="row closed" aria-expanded=${open ? "true" : "false"} aria-controls="bp-panel-${n}" @click=${() => this._toggle(row.entityId)}>
      <span class="tile">${ICONS[row.utility] ?? ""}</span>
      <span class="main">
        <span class="name-line">
          <span class="name muted-name">${row.name}</span>
          <span class="pill closed">${TEXT.closedPill}</span>
        </span>
        <span class="closed-text">${first}</span>
      </span>
      <span class="dash">${DASH}</span>
      <span class="chevron">${CHEVRON}</span>
    </button>${open ? this._renderPanel(row, n) : ""}`;
  }

  // Home Assistant reports the entity unavailable and it has no contract attributes.
  _renderUnavailableRow(row) {
    return html`<div class="row static unavailable">
      <span class="tile">${ICONS.warning}</span>
      <span class="main">
        <span class="name">${row.name}</span>
        <span class="closed-text">${TEXT.unavailable}</span>
      </span>
      <span class="dash">${DASH}</span>
    </div>`;
  }
}

if (!customElements.get("bill-pulse-card")) {
  customElements.define("bill-pulse-card", BillPulseCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "bill-pulse-card")) {
  window.customCards.push({
    type: "bill-pulse-card",
    name: "Bill Pulse Card",
    description: "Forniture di luce, gas e internet di casa.",
    preview: true,
  });
}

console.info(`%c BILL-PULSE-CARD %c ${CARD_VERSION} `, "color:white;background:royalblue", "");
