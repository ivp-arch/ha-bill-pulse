import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard } from "./harness.mjs";

const OLD_LUCE = "sensor.old_luce_riepilogo";
const OLD_GAS = "sensor.old_gas_riepilogo";
const GAS = "sensor.home_gas_riepilogo";

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

const all = () => ({ ...loadFixture("home"), ...loadFixture("edge") });

/** Reads the rows as plain objects; rows are found by the text of their name. */
const readRows = (card) =>
  card.evaluate((el) =>
    [...el.shadowRoot.querySelectorAll(".row")].map((r) => ({
      tag: r.localName,
      text: r.textContent.replace(/\s+/g, " ").trim(),
      name: r.querySelector(".name")?.textContent.trim() ?? null,
      pill: r.querySelector(".pill")?.textContent.trim() ?? null,
      consumption: r.querySelector(".consumption")?.textContent.trim() ?? null,
      cost: r.querySelector(".cost-value")?.textContent.trim() ?? null,
      hasPill: !!r.querySelector(".pill"),
      ariaExpanded: r.getAttribute("aria-expanded"),
      minHeight: r.getBoundingClientRect().height,
      svgs: r.querySelectorAll("svg").length,
      hidden: r.querySelectorAll("svg[aria-hidden='true']").length,
      lock: !!r.querySelector(".tile.error"),
    })),
  );

const rowOf = async (card, includes) => (await readRows(card)).find((r) => r.text.includes(includes));

test("auth_required: static row with lock, expired text and credentials hint", async () => {
  await withCard({}, all(), {}, async ({ card }) => {
    const rows = await readRows(card);
    const r = rows.find((x) => x.text.includes("Accesso scaduto"));
    assert.ok(r);
    assert.equal(r.tag, "div");
    assert.equal(r.ariaExpanded, null);
    assert.ok(r.text.startsWith("Luce · NeN"), r.text);
    assert.ok(r.text.includes("Accesso scaduto: dati non aggiornati"));
    assert.ok(r.text.includes("Reinserisci le credenziali da Impostazioni → Dispositivi e servizi."));
    assert.ok(r.lock);
    assert.ok(r.minHeight >= 64);
    assert.equal(r.svgs, r.hidden);
    // not expandable: clicking does nothing
    await card.evaluate((el) => el.shadowRoot.querySelector(".row:not(button) .tile.error").click());
    assert.equal(await card.evaluate((el) => el.shadowRoot.querySelectorAll(".panel").length), 0);
  });
});

test("closed supply with end_date: pill, terminated text, dash, expandable button", async () => {
  await withCard({ show_closed: true }, loadFixture("home"), {}, async ({ card }) => {
    const r = (await readRows(card)).find((x) => x.text.includes("contratto terminato"));
    assert.ok(r);
    assert.equal(r.tag, "button");
    assert.equal(r.name, "Luce");
    assert.equal(r.pill, "Chiusa");
    assert.ok(r.text.includes("NeN · contratto terminato il 1 dic 2025"), r.text);
    assert.ok(r.text.includes("—"), r.text);
    assert.equal(r.ariaExpanded, "false");
    assert.ok(r.minHeight >= 64);
  });
});

test("closed supply opens the same detail panel as an active one", async () => {
  await withCard({ show_closed: true }, loadFixture("home"), {}, async ({ card }) => {
    const res = await card.evaluate(async (el) => {
      const btn = [...el.shadowRoot.querySelectorAll("button.row")].find((b) => b.textContent.includes("contratto terminato"));
      btn.click();
      await el.updateComplete;
      const panel = el.shadowRoot.getElementById(btn.getAttribute("aria-controls"));
      return {
        expanded: btn.getAttribute("aria-expanded"),
        open: btn.closest("li").classList.contains("open"),
        panel: panel ? panel.textContent.replace(/\s+/g, " ").trim() : null,
        panels: el.shadowRoot.querySelectorAll(".panel").length,
      };
    });
    assert.equal(res.expanded, "true");
    assert.ok(res.open);
    assert.equal(res.panels, 1);
    assert.ok(res.panel.includes("OffertaDue"), res.panel);
    assert.ok(res.panel.includes("Fine contratto1 dic 2025"), res.panel);
    assert.ok(res.panel.includes("Dettagli entità"), res.panel);
  });
});

test("closed supply without end_date: closed supply text", async () => {
  await withCard({ show_closed: true }, loadFixture("home"), {}, async ({ card }) => {
    const r = (await readRows(card)).find((x) => x.text.includes("fornitura chiusa"));
    assert.ok(r);
    assert.equal(r.name, "Gas");
    assert.equal(r.pill, "Chiusa");
    assert.ok(r.text.includes("NeN · fornitura chiusa"), r.text);
    assert.ok(r.text.endsWith("—"));
  });
});

test("closed supply with contract null uses the closed supply text", async () => {
  const states = loadFixture("home");
  states[OLD_LUCE] = { ...states[OLD_LUCE], attributes: { ...states[OLD_LUCE].attributes, contract: null } };
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    const r = (await readRows(card)).find((x) => x.name === "Luce" && x.pill === "Chiusa");
    assert.ok(r.text.includes("NeN · fornitura chiusa"), r.text);
  });
});

test("muted rows (closed, auth, unavailable) never use opacity on any ancestor of their text", async () => {
  await withCard({ show_closed: true, entities: Object.keys(all()) }, all(), {}, async ({ card }) => {
    const bad = await card.evaluate((el) => {
      const out = [];
      const parent = (n) => (n.parentNode instanceof ShadowRoot ? n.parentNode.host : n.parentNode);
      const rows = [...el.shadowRoot.querySelectorAll(".row.static, .row.closed")];
      for (const row of rows) {
        const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
        for (let t = walker.nextNode(); t; t = walker.nextNode()) {
          if (!t.textContent.trim()) continue;
          for (let n = t.parentNode; n && n.nodeType === 1; n = parent(n)) {
            const o = getComputedStyle(n).opacity;
            if (o !== "1") out.push(`${n.localName}.${n.className}: ${o}`);
          }
        }
      }
      return { count: rows.length, kinds: rows.map((r) => [...r.classList].filter((c) => c !== "row" && c !== "static").join(" ")).sort(), out };
    });
    assert.equal(bad.count, 4);
    assert.deepEqual(bad.kinds, ["auth", "closed", "closed", "unavailable"]);
    assert.deepEqual(bad.out, []);
  });
});

test("contract state unavailable WITH attributes stays a normal expandable row", async () => {
  await withCard({}, loadFixture("edge"), {}, async ({ card }) => {
    const rows = await readRows(card);
    const stale = rows.find((r) => r.tag === "button" && r.text.includes("5 kWh"));
    assert.ok(stale, JSON.stringify(rows));
    assert.equal(stale.ariaExpanded, "false");
    await card.evaluate((el) => [...el.shadowRoot.querySelectorAll("button.row")].find((b) => b.textContent.includes("5 kWh")).click());
    await card.evaluate((el) => el.updateComplete);
    const panel = await card.evaluate((el) => el.shadowRoot.querySelector(".panel")?.textContent.replace(/\s+/g, " "));
    assert.match(panel, /Non disponibili/);
  });
});

test("HA-unavailable entity without attributes: static row with entity_id", async () => {
  const states = loadFixture("edge");
  states["sensor.gone_riepilogo"].attributes = { friendly_name: "Qualcosa" };
  await withCard({ entities: ["sensor.gone_riepilogo"] }, states, {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].tag, "div");
    assert.equal(rows[0].name, "sensor.gone_riepilogo");
    assert.ok(rows[0].text.includes("Non disponibile"));
    assert.ok(rows[0].text.endsWith("—"));
    assert.equal(rows[0].ariaExpanded, null);
    assert.ok(rows[0].minHeight >= 64);
    assert.equal(rows[0].svgs, rows[0].hidden);
    assert.equal(await card.evaluate((el) => el.shadowRoot.querySelectorAll("button").length), 0);
  });
});

test("unknown HA state without attributes is also unavailable", async () => {
  const states = { "sensor.x": { state: "unknown", attributes: {} } };
  await withCard({ entities: ["sensor.x"] }, states, {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows[0].name, "sensor.x");
    assert.ok(rows[0].text.includes("Non disponibile"));
  });
});

test("empty supply: no consumption text, dash cost, no pill", async () => {
  await withCard({}, loadFixture("edge"), {}, async ({ card }) => {
    const rows = await readRows(card);
    const r = rows.find((x) => x.tag === "button" && x.consumption === "Consumi non disponibili");
    assert.ok(r);
    assert.equal(r.name, "Gas");
    assert.equal(r.cost, "—");
    assert.equal(r.hasPill, false);
  });
});

/** Fixture clones with null bill / price fields, to exercise the orphan-euro guard. */
function nullFieldStates() {
  const home = loadFixture("home");
  const clone = (id, key, patch) => {
    const c = JSON.parse(JSON.stringify(home[id]));
    Object.assign(c.attributes, patch);
    return { [key]: c };
  };
  const luce = "sensor.home_luce_riepilogo";
  return {
    ...clone(luce, "sensor.null_bill", {
      supply_index: 3,
      last_bill: { amount: null, currency: "EUR", issue_date: null, due_date: null, status: "unpaid" },
    }),
    ...clone(luce, "sensor.null_price", {
      supply_index: 4,
      contract: { offer_name: null, unit_price: null, fixed_fee_monthly: null, monthly_installment: null, annual_cap: null, end_date: null },
    }),
    ...clone(luce, "sensor.overdue_nodate", {
      supply_index: 5,
      last_bill: { amount: null, currency: "EUR", issue_date: null, due_date: null, status: "overdue" },
    }),
  };
}

test("no null, undefined, NaN or lone euro sign anywhere, for every fixture entity", async () => {
  const states = { ...all(), ...nullFieldStates() };
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    const count = await card.evaluate((el) => el.shadowRoot.querySelectorAll("button.row").length);
    // 8 active or stale rows plus the 2 closed ones, which are expandable too.
    assert.equal(count, 10);
    const texts = [await card.evaluate((el) => el.shadowRoot.textContent)];
    for (let i = 0; i < count; i++) {
      const r = await card.evaluate(async (el, i) => {
        const b = el.shadowRoot.querySelectorAll("button.row")[i];
        if (b.getAttribute("aria-expanded") !== "true") b.click();
        await el.updateComplete;
        const panel = b.parentElement.querySelector(".panel");
        return { panel: !!panel, id: b.getAttribute("aria-controls") === panel?.id, text: el.shadowRoot.textContent };
      }, i);
      assert.ok(r.panel && r.id, `panel missing after click on row ${i}`);
      texts.push(r.text);
    }
    for (const text of texts) {
      assert.doesNotMatch(text, /null|undefined|NaN/);
      assert.doesNotMatch(text, /(?<!\d )€/);
    }
  });
});

test("null bill and price fields render dashes and bare pills", async () => {
  await withCard({}, nullFieldStates(), {}, async ({ card }) => {
    const rows = await readRows(card);
    const by = (n) => rows.find((r) => r.name === `Luce ${n}`);
    assert.equal(by(3).pill, "Da pagare");
    assert.equal(by(5).pill, "Scaduta");
    assert.equal(by(4).cost, "—");
    await card.evaluate(async (el) => {
      [...el.shadowRoot.querySelectorAll("button.row")].find((b) => b.querySelector(".name").textContent.trim() === "Luce 3").click();
      await el.updateComplete;
    });
    const kpis = await card.evaluate((el) => [...el.shadowRoot.querySelectorAll(".kpi")].map((k) => `${k.querySelector(".kpi-label").textContent.trim()}=${k.querySelector(".kpi-value").textContent.trim()}`));
    assert.ok(kpis.includes("ULTIMA FATTURA=—"), kpis.join("|"));
  });
});

test("estimated gas consumption carries the (stima) suffix", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    const r = (await readRows(card)).find((x) => x.name === "Gas");
    assert.equal(r.consumption, "12,21 m³ a dicembre 2025 (stima)");
  });
});

test("explicit entities with a closed supply respect show_closed false", async () => {
  const config = { entities: [GAS, OLD_GAS] };
  await withCard(config, loadFixture("home"), {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].name, "Gas");
  });
  await withCard({ ...config, show_closed: true }, loadFixture("home"), {}, async ({ card }) => {
    assert.equal((await readRows(card)).length, 2);
  });
});

test("sort: provider_name decides between same utility and status", async () => {
  const states = loadFixture("home");
  const clone = JSON.parse(JSON.stringify(states["sensor.home_luce_riepilogo"]));
  clone.attributes.provider_name = "Altro";
  clone.attributes.supply_index = 1;
  states["sensor.altro_luce"] = clone;
  await withCard({}, states, {}, async ({ card }) => {
    const order = await card.evaluate((el) => [...el.shadowRoot.querySelectorAll("button.row")].map((b) => b.querySelector(".provider").textContent.trim()));
    assert.deepEqual(order.slice(0, 3), ["Altro", "NeN", "NeN"]);
  });
});

test("auth row without a provider shows the name without a dangling separator", async () => {
  const states = loadFixture("edge");
  const auth = structuredClone(states["sensor.auth_riepilogo"]);
  auth.attributes.provider_name = null;
  auth.attributes.provider = null;
  await withCard({}, { "sensor.auth_riepilogo": auth }, {}, async ({ card }) => {
    const name = await card.evaluate((el) => el.shadowRoot.querySelector(".row.auth .name").textContent.replace(/\s+/g, " ").trim());
    assert.equal(name, "Luce");
  });
});

test("explicit entities: an unavailable value sensor is skipped, an unavailable summary is kept", async () => {
  const home = loadFixture("home");
  const states = {
    "sensor.old_gas_riepilogo": home["sensor.old_gas_riepilogo"],
    "sensor.x_riepilogo": { state: "unavailable", attributes: {} },
    "sensor.x_ultimo_consumo": { state: "unknown", attributes: { unit_of_measurement: "kWh" } },
    "sensor.x_prezzo": { state: "0.44", attributes: { unit_of_measurement: "€/m³" } },
  };
  const entities = [
    { entity_id: "sensor.old_gas_riepilogo", platform: "bill_pulse", translation_key: "summary", hidden: false },
    { entity_id: "sensor.x_riepilogo", platform: "bill_pulse", translation_key: "summary", hidden: false },
    { entity_id: "sensor.x_ultimo_consumo", platform: "bill_pulse", translation_key: "last_consumption", hidden: false },
    { entity_id: "sensor.x_prezzo", platform: "bill_pulse", translation_key: "unit_price", hidden: false },
  ];
  const config = { show_closed: true, entities: Object.keys(states) };
  await withCard(config, states, { entities }, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => r.name), ["Gas", "sensor.x_riepilogo"], JSON.stringify(rows));
  });
});

test("discovery keeps a restored unavailable summary entity and skips value sensors", async () => {
  const states = {
    "sensor.restored_riepilogo": { state: "unavailable", attributes: {} },
    "sensor.restored_prezzo": { state: "unavailable", attributes: {} },
  };
  const entities = [
    { entity_id: "sensor.restored_riepilogo", platform: "bill_pulse", translation_key: "summary", hidden: false },
    { entity_id: "sensor.restored_prezzo", platform: "bill_pulse", translation_key: "unit_price", hidden: false },
  ];
  await withCard({}, states, { entities }, async ({ card }) => {
    const rows = await readRows(card);
    assert.equal(rows.length, 1, JSON.stringify(rows));
    assert.equal(rows[0].tag, "div");
    assert.equal(rows[0].name, "sensor.restored_riepilogo");
    assert.ok(rows[0].text.includes("Non disponibile"));
    const shadow = await card.evaluate((el) => el.shadowRoot.textContent);
    assert.ok(!shadow.includes("Nessuna fornitura di Bill Pulse"));
    // not an active supply
    assert.equal(await card.evaluate((el) => el.shadowRoot.querySelector(".count")?.textContent.trim()), "0 forniture attive");
  });
});

test("restored unavailable supplies sort after active ones and before closed ones", async () => {
  const states = { ...loadFixture("home"), "sensor.restored_riepilogo": { state: "unknown", attributes: {} } };
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    const names = (await readRows(card)).map((r) => r.name);
    assert.deepEqual(names, ["Luce", "Luce 2", "Gas", "sensor.restored_riepilogo", "Luce", "Gas"]);
    assert.equal(await card.evaluate((el) => el.shadowRoot.querySelector(".count").textContent.trim()), "3 forniture attive · 2 chiuse");
  });
});
