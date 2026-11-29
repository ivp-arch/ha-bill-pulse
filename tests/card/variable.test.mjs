import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard } from "./harness.mjs";

const GAS = "sensor.octopus_gas_riepilogo";
const FIXED_GAS = "sensor.home_gas_riepilogo";

async function withCard(states, fn) {
  const ctx = await openCard({}, states, {});
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

const read = (card) =>
  card.evaluate(async (el) => {
    el.shadowRoot.querySelector("button.row").click();
    await el.updateComplete;
    const t = (n) => n.textContent.trim();
    const root = el.shadowRoot;
    return {
      cost: t(root.querySelector(".cost-value")),
      meta: t(root.querySelector(".cost-meta")),
      facts: [...root.querySelectorAll(".panel .fact")].map((f) => [t(f.querySelector(".fact-label")), t(f.querySelector(".fact-value"))]),
      text: root.textContent,
    };
  });

test("variable offer: row shows Variabile with PREZZO", async () => {
  await withCard(loadFixture("variable"), async ({ card }) => {
    const r = await read(card);
    assert.equal(r.cost, "Variabile");
    assert.equal(r.meta, "PREZZO");
  });
});

test("variable offer: detail shows Variabile, Spread and fixed fee", async () => {
  await withCard(loadFixture("variable"), async ({ card }) => {
    const r = await read(card);
    assert.deepEqual(r.facts, [
      ["Offerta", "Octopus Flex Gas"],
      ["Prezzo gas", "Variabile"],
      ["Spread", "0,06 €/Smc"],
      ["Quota fissa", "7,00 €/mese"],
    ]);
    assert.doesNotMatch(r.text, /null|undefined|NaN/);
  });
});

test("fixed offer still shows its price and no Spread", async () => {
  await withCard({ [FIXED_GAS]: loadFixture("home")[FIXED_GAS] }, async ({ card }) => {
    const r = await read(card);
    assert.equal(r.cost, "0,44 €/m³");
    assert.ok(r.facts.some(([l, v]) => l === "Prezzo gas" && v === "0,44 €/m³"));
    assert.ok(!r.facts.some(([l]) => l === "Spread"));
  });
});

test("variable offer without a spread omits Spread; installment wins the row", async () => {
  const states = loadFixture("variable");
  states[GAS].attributes.contract.price_spread = null;
  await withCard(states, async ({ card }) => {
    const r = await read(card);
    assert.ok(!r.facts.some(([l]) => l === "Spread"));
  });
  const s2 = loadFixture("variable");
  s2[GAS].attributes.contract.monthly_installment = 50;
  await withCard(s2, async ({ card }) => {
    const r = await read(card);
    assert.equal(r.cost, "50,00 €");
    assert.equal(r.meta, "RATA MENSILE");
  });
});
