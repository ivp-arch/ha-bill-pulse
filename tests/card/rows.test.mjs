import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard } from "./harness.mjs";

const LUCE = "sensor.home_luce_riepilogo";
const LUCE2 = "sensor.home_luce_2_riepilogo";
const GAS = "sensor.home_gas_riepilogo";
const OLD_LUCE = "sensor.old_luce_riepilogo";
const OLD_GAS = "sensor.old_gas_riepilogo";

/** Runs fn with an open card, always closing the browser. */
async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

const readRows = (card) =>
  card.evaluate((el) => {
    const t = (r, sel) => r.querySelector(sel)?.textContent.trim() ?? null;
    return [...el.shadowRoot.querySelectorAll(".row")].map((r) => ({
      tag: r.localName,
      name: t(r, ".name"),
      pill: t(r, ".pill"),
      provider: t(r, ".provider"),
      consumption: t(r, ".consumption"),
      cost: t(r, ".cost-value"),
      meta: t(r, ".cost-meta"),
      ariaExpanded: r.getAttribute("aria-expanded"),
      ariaControls: r.getAttribute("aria-controls"),
    }));
  });

const readHeader = (card) =>
  card.evaluate((el) => ({
    title: el.shadowRoot.querySelector(".title")?.textContent.trim() ?? null,
    count: el.shadowRoot.querySelector(".count")?.textContent.trim() ?? null,
    empty: el.shadowRoot.querySelector(".empty")?.textContent.trim() ?? null,
  }));

const withAttrs = (id, patch) => {
  const states = loadFixture("home");
  states[id] = { ...states[id], attributes: { ...states[id].attributes, ...patch } };
  return states;
};

test("default title is Casa and the count excludes closed supplies", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const h = await readHeader(card);
    assert.equal(h.title, "Casa");
    assert.equal(h.count, "3 forniture attive");
    assert.equal((await readRows(card)).length, 3);
  });
});

test("custom title is shown", async () => {
  await withCard({ title: "Appartamento" }, loadFixture("home"), {}, async ({ card }) => {
    assert.equal((await readHeader(card)).title, "Appartamento");
  });
});

test("show_closed adds the closed supplies and the closed count", async () => {
  await withCard({ show_closed: true }, loadFixture("home"), {}, async ({ card }) => {
    assert.equal((await readHeader(card)).count, "3 forniture attive · 2 chiuse");
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => r.name), ["Luce", "Luce 2", "Gas", "Luce", "Gas"]);
  });
});

test("singular header texts", async () => {
  const states = loadFixture("home");
  delete states[LUCE2];
  delete states[GAS];
  delete states[OLD_GAS];
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    assert.equal((await readHeader(card)).count, "1 fornitura attiva · 1 chiusa");
  });
});

test("rows are ordered electricity before gas, by supply index", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => r.name), ["Luce", "Luce 2", "Gas"]);
  });
});

test("electricity row shows pill, provider, consumption and installment", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const [luce] = await readRows(card);
    assert.equal(luce.tag, "button");
    assert.equal(luce.pill, "Da pagare · 3 dic");
    assert.equal(luce.provider, "NeN");
    assert.equal(luce.consumption, "7,2 kWh il 30 nov");
    assert.equal(luce.cost, "98,55 €");
    assert.equal(luce.meta, "RATA MENSILE");
  });
});

test("gas row shows paid pill, month consumption with estimate and unit price", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const gas = (await readRows(card))[2];
    assert.equal(gas.pill, "Pagata");
    assert.equal(gas.consumption, "12,21 m³ a dicembre 2025 (stima)");
    assert.equal(gas.cost, "0,44 €/m³");
    assert.equal(gas.meta, "PREZZO");
  });
});

test("contract unsupported gives a dash cost with no meta", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const luce2 = (await readRows(card))[1];
    assert.equal(luce2.cost, "—");
    assert.equal(luce2.meta, null);
    assert.equal(luce2.pill, "Pagata");
    assert.equal(luce2.consumption, "6,1 kWh il 11 nov");
  });
});

test("normal rows are buttons with aria-expanded and aria-controls by position", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => [r.tag, r.ariaExpanded, r.ariaControls]), [
      ["button", "false", "bp-panel-0"],
      ["button", "false", "bp-panel-1"],
      ["button", "false", "bp-panel-2"],
    ]);
  });
});

test("entities: [] behaves like no entities", async () => {
  await withCard({ entities: [] }, loadFixture("home"), {}, async ({ card }) => {
    assert.deepEqual((await readRows(card)).map((r) => r.name), ["Luce", "Luce 2", "Gas"]);
  });
});

test("explicit entities keep the given order and skip missing or foreign ones", async () => {
  const states = loadFixture("home");
  states["sensor.other"] = { state: "5", attributes: {} };
  const config = { entities: [GAS, "sensor.missing", "sensor.other", LUCE] };
  await withCard(config, states, {}, async ({ card }) => {
    assert.deepEqual((await readRows(card)).map((r) => r.name), ["Gas", "Luce"]);
  });
});

test("discovery ignores hidden entities and other platforms", async () => {
  const states = loadFixture("home");
  const entities = [
    { entity_id: LUCE, platform: "bill_pulse", hidden: true },
    { entity_id: LUCE2, platform: "bill_pulse", hidden: false },
    { entity_id: GAS, platform: "other", hidden: false },
  ];
  await withCard({}, states, { entities }, async ({ card }) => {
    assert.deepEqual((await readRows(card)).map((r) => r.name), ["Luce 2"]);
  });
});

test("no supply at all shows the empty card text", async () => {
  await withCard({}, {}, {}, async ({ card }) => {
    const h = await readHeader(card);
    assert.equal(h.empty, "Nessuna fornitura di Bill Pulse. Aggiungi l'integrazione o scegli le entità.");
    assert.equal((await readRows(card)).length, 0);
  });
});

test("only closed supplies with show_closed false shows the no-active text", async () => {
  const states = loadFixture("home");
  for (const id of [LUCE, LUCE2, GAS]) delete states[id];
  await withCard({}, states, {}, async ({ card }) => {
    const h = await readHeader(card);
    assert.equal(h.empty, "Nessuna fornitura attiva. Attiva «Mostra forniture chiuse» nelle opzioni della card.");
    assert.equal((await readRows(card)).length, 0);
  });
});

test("dates and months do not shift in America/New_York", async () => {
  await withCard({}, loadFixture("home"), { timezoneId: "America/New_York" }, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows[0].pill, "Da pagare · 3 dic");
    assert.equal(rows[0].consumption, "7,2 kWh il 30 nov");
    assert.equal(rows[2].consumption, "12,21 m³ a dicembre 2025 (stima)");
  });
});

test("overdue pill, with and without due date", async () => {
  const s1 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: "2026-11-01", due_date: "2026-12-03", status: "overdue" } });
  await withCard({}, s1, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, "Scaduta · 3 dic"));
  const s2 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: "2026-11-01", due_date: null, status: "overdue" } });
  await withCard({}, s2, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, "Scaduta"));
  const s3 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: "2026-11-01", due_date: null, status: "unpaid" } });
  await withCard({}, s3, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, "Da pagare"));
});

test("scheduled direct debit pill, with and without due date", async () => {
  const s1 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: "2026-11-01", due_date: "2026-12-03", status: "scheduled" } });
  await withCard({}, s1, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, "In addebito · 3 dic"));
  const s2 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: "2026-11-01", due_date: null, status: "scheduled" } });
  await withCard({}, s2, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, "In addebito"));
});

test("unknown or missing bill gives no pill", async () => {
  const s1 = withAttrs(LUCE, { last_bill: { amount: 1, currency: "EUR", issue_date: null, due_date: null, status: "unknown" } });
  await withCard({}, s1, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, null));
  const s2 = withAttrs(LUCE, { last_bill: null });
  await withCard({}, s2, {}, async ({ card }) => assert.equal((await readRows(card))[0].pill, null));
});

test("hourly consumption and null period", async () => {
  const base = { unit: "kWh", tou: null, estimated: false, value: 0.4 };
  const s1 = withAttrs(LUCE, { consumption: { ...base, granularity: "hour", period: "2026-11-30T14:00" } });
  await withCard({}, s1, {}, async ({ card }) =>
    assert.equal((await readRows(card))[0].consumption, "0,4 kWh alle 14:00 del 30 nov"));
  const s2 = withAttrs(LUCE, { consumption: { ...base, granularity: "day", period: null } });
  await withCard({}, s2, {}, async ({ card }) => assert.equal((await readRows(card))[0].consumption, "0,4 kWh"));
});

test("missing consumption value or object shows the unavailable text", async () => {
  const s1 = withAttrs(LUCE, { consumption: { unit: "kWh", tou: null, estimated: false, value: null, granularity: "day", period: "2026-11-30" } });
  await withCard({}, s1, {}, async ({ card }) => assert.equal((await readRows(card))[0].consumption, "Consumi non disponibili"));
  const s2 = withAttrs(LUCE, { consumption: null });
  await withCard({}, s2, {}, async ({ card }) => {
    const r = (await readRows(card))[0];
    assert.equal(r.consumption, "Consumi non disponibili");
    // Installment still wins; with it removed the price unit comes from contract.unit only.
    assert.equal(r.cost, "98,55 €");
  });
  const s3 = withAttrs(LUCE, { consumption: null, contract: { offer_name: null, unit_price: 0.4265, fixed_fee_monthly: null, monthly_installment: null, annual_cap: null, end_date: null, unit: null } });
  await withCard({}, s3, {}, async ({ card }) => assert.equal((await readRows(card))[0].cost, "0,4265 €"));
  const s4 = withAttrs(GAS, { consumption: null });
  await withCard({}, s4, {}, async ({ card }) => assert.equal((await readRows(card))[2].cost, "0,44 €/m³"));
});

test("auth_required and HA-unavailable entities are static rows; closed ones are buttons", async () => {
  const states = { ...loadFixture("home"), ...loadFixture("edge") };
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    const rows = await readRows(card);
    const statics = rows.filter((r) => r.tag !== "button");
    // auth_required and the HA-unavailable summary are static; the others (closed and stale included) are buttons.
    assert.equal(statics.length, 2);
    for (const r of statics) {
      assert.ok(r.name);
      assert.equal(r.ariaExpanded, null);
    }
    assert.ok(statics.some((r) => r.provider === "NeN"));
    assert.equal(rows.filter((r) => r.tag === "button").length, 7);
  });
});

test("explicit entities include an HA-unavailable entity but skip one without contract_version", async () => {
  const states = { ...loadFixture("edge"), "sensor.plain": { state: "3", attributes: {} } };
  const config = { entities: ["sensor.gone_riepilogo", "sensor.plain", "sensor.empty_riepilogo"] };
  await withCard(config, states, {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows.length, 2);
    assert.equal(rows[0].tag, "div");
    assert.equal(rows[1].name, "Gas");
  });
});

test("without hass.entities, falls back to sensors with contract_version and supply_status", async () => {
  const states = { ...loadFixture("home"), "sensor.plain": { state: "3", attributes: {} } };
  await withCard({}, states, {}, async ({ card, page }) => {
    await card.evaluate(async (el) => {
      el.hass = { ...el.hass, entities: undefined };
      await el.updateComplete;
    });
    assert.deepEqual((await readRows(card)).map((r) => r.name), ["Luce", "Luce 2", "Gas"]);
    void page;
  });
});

test("price unit comes from contract.unit when consumption is null", async () => {
  const contract = { ...loadFixture("home")[GAS].attributes.contract, unit_price: 0.3, monthly_installment: null };
  const states = withAttrs(GAS, { consumption: null, contract: { ...contract, unit: "kWh" } });
  await withCard({ entities: [GAS] }, states, {}, async ({ card }) => {
    assert.equal((await readRows(card))[0].cost, "0,3 €/kWh");
  });
});

test("price without any unit has no dangling slash", async () => {
  const contract = { ...loadFixture("home")[GAS].attributes.contract, unit_price: 0.3, unit: null };
  const states = withAttrs(GAS, { consumption: null, contract });
  await withCard({ entities: [GAS] }, states, {}, async ({ card }) => {
    assert.equal((await readRows(card))[0].cost, "0,3 €");
  });
});
