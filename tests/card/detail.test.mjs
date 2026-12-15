import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard, setHass } from "./harness.mjs";

const LUCE = "sensor.home_luce_riepilogo";
const LUCE2 = "sensor.home_luce_2_riepilogo";
const GAS = "sensor.home_gas_riepilogo";

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

const buttons = (card) => card.evaluate((el) => [...el.shadowRoot.querySelectorAll("button.row")].map((b) => b.querySelector(".name").textContent.trim()));
const click = (card, i) =>
  card.evaluate(async (el, i) => {
    el.shadowRoot.querySelectorAll("button.row")[i].click();
    await el.updateComplete;
  }, i);
const expanded = (card) => card.evaluate((el) => [...el.shadowRoot.querySelectorAll("button.row")].map((b) => b.getAttribute("aria-expanded")));

/** Reads the open panel: KPIs, facts, updates. */
const panel = (card) =>
  card.evaluate((el) => {
    const p = el.shadowRoot.querySelector(".panel");
    if (!p) return null;
    const t = (n) => n.textContent.trim();
    return {
      id: p.id,
      prevId: p.previousElementSibling?.getAttribute("aria-controls") ?? null,
      kpis: [...p.querySelectorAll(".kpi")].map((k) => [t(k.querySelector(".kpi-label")), t(k.querySelector(".kpi-value"))]),
      facts: [...p.querySelectorAll(".fact")].map((f) => [t(f.querySelector(".fact-label")), t(f.querySelector(".fact-value"))]),
      updates: [...p.querySelectorAll(".update")].map((u) => ({
        label: t(u.querySelector(".update-label")),
        value: t(u.querySelector(".update-value")),
        warn: u.querySelector(".update-value").classList.contains("warn"),
      })),
      hasUpdates: !!p.querySelector(".updates"),
      hasFacts: !!p.querySelector(".facts"),
      more: p.querySelector("button.more")?.textContent.trim() ?? null,
    };
  });

test("no row is open initially", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    assert.deepEqual(await expanded(card), ["false", "false", "false"]);
    assert.equal(await panel(card), null);
  });
});

test("opening Luce shows KPIs, facts and updates", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await click(card, 0);
    assert.deepEqual(await expanded(card), ["true", "false", "false"]);
    const p = await panel(card);
    assert.equal(p.id, "bp-panel-0");
    assert.equal(p.prevId, "bp-panel-0");
    assert.deepEqual(p.kpis, [
      ["ULTIMO GIORNO", "7,2 kWh"],
      ["FATTURA", "62,40 €"],
      ["SCADENZA", "3 dic"],
    ]);
    assert.deepEqual(p.facts, [
      ["Offerta", "Tre"],
      ["Prezzo energia", "0,4265 €/kWh"],
      ["Rata mensile", "98,55 €"],
      ["Fine contratto", "1 dic 2027"],
    ]);
    assert.deepEqual(p.updates, [
      { label: "Consumi", value: "13 nov, 08:10", warn: false },
      { label: "Contratto", value: "13 nov, 08:10", warn: false },
      { label: "Fattura", value: "13 nov, 08:10", warn: false },
    ]);
    assert.equal(p.more, "Dettagli entità");
  });
});

test("panel sits in the same li right after the button and the row gets the open class", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await click(card, 0);
    const r = await card.evaluate((el) => {
      const li = el.shadowRoot.querySelectorAll(".rows > li")[0];
      return { sibling: li.children[1]?.className, open: li.classList.contains("open"), otherOpen: el.shadowRoot.querySelectorAll(".rows > li.open").length };
    });
    assert.equal(r.sibling.includes("panel"), true);
    assert.equal(r.open, true);
    assert.equal(r.otherOpen, 1);
  });
});

test("Gas: month KPI label, paid status, estimated has no suffix in the KPI", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await click(card, 2);
    const p = await panel(card);
    assert.equal(p.id, "bp-panel-2");
    assert.deepEqual(p.kpis, [
      ["DIC 2025", "12,21 m³"],
      ["FATTURA", "37,32 €"],
      ["STATO", "Pagata"],
    ]);
    assert.deepEqual(p.facts, [
      ["Offerta", "Uno"],
      ["Prezzo gas", "0,44 €/m³"],
      ["Fine contratto", "1 nov 2026"],
    ]);
  });
});

test("Luce 2: error block with last update date in warning tone, unsupported block", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await click(card, 1);
    const p = await panel(card);
    assert.equal(p.hasFacts, false);
    assert.deepEqual(p.kpis[2], ["STATO", "Pagata"]);
    assert.deepEqual(p.updates, [
      { label: "Consumi", value: "Non disponibili · ultimo dato 11 nov", warn: true },
      { label: "Contratto", value: "Non fornito", warn: false },
      { label: "Fattura", value: "13 nov, 08:10", warn: false },
    ]);
  });
});

test("error without date, pending, missing blocks and null values", async () => {
  const states = loadFixture("home");
  const a = states[LUCE].attributes;
  states[LUCE] = {
    ...states[LUCE],
    attributes: {
      ...a,
      consumption: null,
      last_bill: null,
      blocks: { consumption: { status: "error", updated_at: null }, contract: { status: "pending", updated_at: null }, bill: { status: "ok", updated_at: "2026-11-13T07:10:00+00:00" } },
    },
  };
  await withCard({}, states, {}, async ({ card }) => {
    await click(card, 0);
    const p = await panel(card);
    assert.deepEqual(p.kpis, [["CONSUMI", "—"], ["FATTURA", "—"], ["STATO", "—"]]);
    assert.deepEqual(p.updates.map((u) => [u.value, u.warn]), [["Non disponibili", true], ["In attesa", false], ["13 nov, 08:10", false]]);
    const noBlocks = loadFixture("home");
    delete noBlocks[LUCE].attributes.blocks;
    await setHass(card, { states: noBlocks });
    assert.equal((await panel(card)).hasUpdates, false);
  });
});

test("overdue shows SCADENZA; annual cap is grouped; fixed fee has /mese", async () => {
  const states = loadFixture("home");
  const a = states[LUCE].attributes;
  states[LUCE] = {
    ...states[LUCE],
    attributes: {
      ...a,
      last_bill: { ...a.last_bill, status: "overdue" },
      contract: { ...a.contract, fixed_fee_monthly: 12.5, annual_cap: 2700 },
    },
  };
  await withCard({}, states, {}, async ({ card }) => {
    await click(card, 0);
    const p = await panel(card);
    assert.deepEqual(p.kpis[2], ["SCADENZA", "3 dic"]);
    assert.deepEqual(p.facts.filter(([l]) => l === "Quota fissa" || l === "Tetto annuo"), [["Quota fissa", "12,50 €/mese"], ["Tetto annuo", "2.700 kWh"]]);
  });
});

test("scheduled direct debit shows ADDEBITO, or STATO without a due date", async () => {
  for (const [due, kpi] of [["2026-12-03", ["ADDEBITO", "3 dic"]], [null, ["STATO", "In addebito"]]]) {
    const states = loadFixture("home");
    const a = states[LUCE].attributes;
    states[LUCE] = { ...states[LUCE], attributes: { ...a, last_bill: { ...a.last_bill, status: "scheduled", due_date: due } } };
    await withCard({}, states, {}, async ({ card }) => {
      await click(card, 0);
      assert.deepEqual((await panel(card)).kpis[2], kpi);
    });
  }
});

test("hourly consumption uses ULTIMA ORA", async () => {
  const states = loadFixture("home");
  const a = states[LUCE].attributes;
  states[LUCE] = { ...states[LUCE], attributes: { ...a, consumption: { ...a.consumption, granularity: "hour", period: "2026-11-30T14:00" } } };
  await withCard({}, states, {}, async ({ card }) => {
    await click(card, 0);
    assert.deepEqual((await panel(card)).kpis[0], ["ULTIMA ORA", "7,2 kWh"]);
  });
});

test("updates are formatted in hass.config.time_zone", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await setHass(card, { config: { time_zone: "America/New_York" } });
    await click(card, 0);
    assert.equal((await panel(card)).updates[0].value, "13 nov, 02:10");
  });
});

test("opening another row closes the first; clicking the open row closes it", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await click(card, 0);
    await click(card, 2);
    assert.deepEqual(await expanded(card), ["false", "false", "true"]);
    assert.equal((await panel(card)).id, "bp-panel-2");
    await click(card, 2);
    assert.deepEqual(await expanded(card), ["false", "false", "false"]);
    assert.equal(await panel(card), null);
  });
});

test("Dettagli entità fires hass-more-info with the entity id", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    await card.evaluate((el) => {
      window.__ev = [];
      document.addEventListener("hass-more-info", (e) => window.__ev.push({ id: e.detail.entityId, bubbles: e.bubbles, composed: e.composed }));
    });
    await click(card, 1);
    await card.evaluate((el) => el.shadowRoot.querySelector("button.more").click());
    const ev = await card.evaluate(() => window.__ev);
    assert.deepEqual(ev, [{ id: LUCE2, bubbles: true, composed: true }]);
  });
});

test("setHass with new states keeps the row open and focused", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ page, card }) => {
    await card.evaluate((el) => el.shadowRoot.querySelectorAll("button.row")[0].focus());
    await page.keyboard.press("Enter");
    const next = loadFixture("home");
    next[LUCE].attributes.consumption.value = 9.9;
    await setHass(card, { states: next });
    const r = await card.evaluate((el) => {
      const a = el.shadowRoot.activeElement;
      return { focused: a?.localName === "button" && a.querySelector(".name")?.textContent.trim(), expanded: a?.getAttribute("aria-expanded") };
    });
    assert.deepEqual(r, { focused: "Luce", expanded: "true" });
    assert.equal((await panel(card)).kpis[0][1], "9,9 kWh");
  });
});

test("Tab reaches the row buttons in visual order, then the panel button", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ page, card }) => {
    const focusName = () =>
      card.evaluate((el) => {
        const a = el.shadowRoot.activeElement;
        return a ? a.querySelector(".name")?.textContent.trim() ?? a.textContent.trim() : null;
      });
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Luce");
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Luce 2");
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Gas");
    await click(card, 1);
    await card.evaluate((el) => el.shadowRoot.querySelectorAll("button.row")[0].focus());
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Luce 2");
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Dettagli entità");
    await page.keyboard.press("Tab");
    assert.equal(await focusName(), "Gas");
  });
});

test("controls and chevron: button target >= 44px, chevron rotated 180deg when open", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ card }) => {
    // Transitions off so the computed transform is the final one, not a mid-animation frame.
    await card.evaluate((el) => {
      const style = document.createElement("style");
      style.textContent = "* { transition: none !important; }";
      el.shadowRoot.appendChild(style);
    });
    await click(card, 0);
    const r = await card.evaluate((el) => {
      const more = el.shadowRoot.querySelector("button.more").getBoundingClientRect();
      const svgs = el.shadowRoot.querySelectorAll("button.row .chevron svg");
      return { h: more.height, open: getComputedStyle(svgs[0]).transform, closed: getComputedStyle(svgs[1]).transform };
    });
    assert.ok(r.h >= 44);
    const m = /^matrix\(([^)]+)\)$/.exec(r.open);
    assert.ok(m, r.open);
    const [a, b, c, d] = m[1].split(",").map(Number);
    // rotate(180deg) = matrix(-1, 0, 0, -1, 0, 0)
    assert.ok(Math.abs(a + 1) < 1e-6 && Math.abs(d + 1) < 1e-6 && Math.abs(b) < 1e-6 && Math.abs(c) < 1e-6, r.open);
    assert.equal(r.closed, "none");
  });
});

test("price and annual cap use contract.unit, or no unit when none is given", async () => {
  const states = loadFixture("home");
  const a = states[LUCE].attributes;
  states[LUCE] = { ...states[LUCE], attributes: { ...a, consumption: null, contract: { ...a.contract, unit_price: 0.3, annual_cap: 2700, unit: "Smc" } } };
  await withCard({}, states, {}, async ({ card }) => {
    await click(card, 0);
    const facts = (await panel(card)).facts.filter(([l]) => l === "Prezzo energia" || l === "Tetto annuo");
    assert.deepEqual(facts, [["Prezzo energia", "0,3 €/Smc"], ["Tetto annuo", "2.700 Smc"]]);
    const none = loadFixture("home");
    none[LUCE] = { ...none[LUCE], attributes: { ...a, consumption: null, contract: { ...a.contract, unit_price: 0.3, annual_cap: 2700, unit: null } } };
    await setHass(card, { states: none });
    const f2 = (await panel(card)).facts.filter(([l]) => l === "Prezzo energia" || l === "Tetto annuo");
    assert.deepEqual(f2, [["Prezzo energia", "0,3 €"], ["Tetto annuo", "2.700"]]);
  });
});
