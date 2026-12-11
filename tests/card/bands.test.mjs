import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard } from "./harness.mjs";

const LUCE = "sensor.plenitude_luce_riepilogo";

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

/** Fixture with consumption fields replaced (null removes nothing: it sets null). */
function withConsumption(patch) {
  const states = loadFixture("bands");
  const a = states[LUCE].attributes;
  states[LUCE] = { ...states[LUCE], attributes: { ...a, consumption: { ...a.consumption, ...patch } } };
  return states;
}

const openFirst = (card) =>
  card.evaluate(async (el) => {
    el.shadowRoot.querySelector("button.row").click();
    await el.updateComplete;
  });

/** Reads the bands section of the open panel, or null when absent. */
const bands = (card) =>
  card.evaluate((el) => {
    const s = el.shadowRoot.querySelector(".panel .bands");
    if (!s) return null;
    const t = (n) => n.textContent.trim();
    return {
      title: t(s.querySelector(".section-title")),
      titleTag: s.querySelector(".section-title").localName,
      list: s.querySelector(".band-list")?.localName ?? null,
      rows: [...s.querySelectorAll(".band")].map((b) => ({
        tag: b.localName,
        label: t(b.querySelector(".band-label")),
        kwh: t(b.querySelector(".band-kwh")),
        share: t(b.querySelector(".band-share")),
        barHidden: b.querySelector(".band-bar").getAttribute("aria-hidden"),
        fillStyle: b.querySelector(".band-fill").style.width,
        fillRatio: b.querySelector(".band-fill").getBoundingClientRect().width / b.querySelector(".band-bar").getBoundingClientRect().width,
      })),
      text: s.textContent.replace(/\s+/g, " ").trim(),
      // KPIs first, then the month in progress, bands, contract facts (mockup order).
      order: [...el.shadowRoot.querySelector(".panel").children].map((c) => c.className.split(" ")[0]),
    };
  });

const panelText = (card) => card.evaluate((el) => el.shadowRoot.querySelector(".panel").textContent);

test("bands: title with month and year, three rows with kWh, share and bar width", async () => {
  await withCard({}, loadFixture("bands"), {}, async ({ card }) => {
    await openFirst(card);
    const b = await bands(card);
    assert.equal(b.title, "FASCE · OTTOBRE 2026");
    assert.equal(b.titleTag, "h3");
    assert.equal(b.list, "ul");
    assert.deepEqual(
      b.rows.map((r) => [r.tag, r.label, r.kwh, r.share, r.barHidden, r.fillStyle]),
      [
        ["li", "F1", "104,12 kWh", "42%", "true", "41.9%"],
        ["li", "F2", "77,5 kWh", "31%", "true", "31.2%"],
        ["li", "F3", "67 kWh", "27%", "true", "26.9%"],
      ],
    );
    for (const [r, share] of b.rows.map((r, i) => [r, [41.9, 31.2, 26.9][i]])) {
      assert.ok(Math.abs(r.fillRatio * 100 - share) < 0.5, `${r.label}: rendered ${r.fillRatio * 100}% vs ${share}%`);
    }
    assert.deepEqual(b.order.slice(0, 4), ["kpis", "to-date", "bands", "facts"]);
  });
});

test("bands: no total or derived figure, no null/undefined/NaN in the panel", async () => {
  await withCard({}, loadFixture("bands"), {}, async ({ card }) => {
    await openFirst(card);
    const b = await bands(card);
    // Only the given values: the section shows no sum of the bands.
    assert.equal(b.text, "FASCE · OTTOBRE 2026 F1 104,12 kWh 42% F2 77,5 kWh 31% F3 67 kWh 27%");
    assert.doesNotMatch(await panelText(card), /null|undefined|NaN/);
  });
});

test("bands: title without month when the period is missing or not a month", async () => {
  for (const period of [null, "2026-10-31", "ottobre"]) {
    await withCard({}, withConsumption({ period }), {}, async ({ card }) => {
      await openFirst(card);
      const b = await bands(card);
      assert.equal(b.title, "FASCE", `period ${period}`);
      assert.equal(b.rows.length, 3);
      assert.doesNotMatch(await panelText(card), /null|undefined|NaN/);
    });
  }
});

test("bands: section absent when tou or tou_share is missing or incomplete", async () => {
  const cases = [
    { tou: null },
    { tou_share: null },
    { tou: null, tou_share: null },
    { tou_share: { F1: 41.9, F2: 31.2 } },
    { tou_share: { F1: 41.9, F2: null, F3: 26.9 } },
    { tou: { F1: 104.123, F2: "77,5", F3: 67 } },
    { tou_share: "41.9" },
  ];
  for (const patch of cases) {
    await withCard({}, withConsumption(patch), {}, async ({ card }) => {
      await openFirst(card);
      assert.equal(await bands(card), null, JSON.stringify(patch));
      assert.doesNotMatch(await panelText(card), /null|undefined|NaN|FASCE/);
    });
  }
  // Attributes of NeN / Octopus supplies (tou and tou_share null) and a null consumption.
  const home = loadFixture("home");
  const nullConsumption = loadFixture("bands");
  nullConsumption[LUCE].attributes.consumption = null;
  for (const states of [home, nullConsumption]) {
    await withCard({}, states, {}, async ({ card }) => {
      await openFirst(card);
      assert.equal(await bands(card), null);
    });
  }
});

test("bands: shares round to whole percentages, the bar keeps the given value", async () => {
  await withCard({}, withConsumption({ tou_share: { F1: 41.5, F2: 0.4, F3: 99.6 } }), {}, async ({ card }) => {
    await openFirst(card);
    const b = await bands(card);
    assert.deepEqual(b.rows.map((r) => [r.share, r.fillStyle]), [["42%", "41.5%"], ["0%", "0.4%"], ["100%", "99.6%"]]);
  });
});

test("bands: the bar width is clamped to 0-100 for CSS, the text shows the given value", async () => {
  await withCard({}, withConsumption({ tou_share: { F1: 120, F2: -5, F3: 0 } }), {}, async ({ card }) => {
    await openFirst(card);
    const b = await bands(card);
    assert.deepEqual(b.rows.map((r) => [r.share, r.fillStyle]), [["120%", "100%"], ["-5%", "0%"], ["0%", "0%"]]);
  });
});

test("bands: 320px wide, no horizontal overflow", async () => {
  await withCard({}, withConsumption({ tou: { F1: 123456.789, F2: 77.5, F3: 67 } }), { width: 320 }, async ({ card }) => {
    await openFirst(card);
    const over = await card.evaluate((el) => {
      const out = [];
      const panel = el.shadowRoot.querySelector(".panel").getBoundingClientRect();
      for (const n of el.shadowRoot.querySelectorAll(".bands, .band, .band > *")) {
        if (n.scrollWidth > n.clientWidth + 0.5 && n.clientWidth > 0) out.push(`${n.className}: ${n.scrollWidth} > ${n.clientWidth}`);
        if (n.getBoundingClientRect().right > panel.right + 0.5) out.push(`${n.className} outside the panel`);
      }
      return out;
    });
    assert.deepEqual(over, []);
  });
});
