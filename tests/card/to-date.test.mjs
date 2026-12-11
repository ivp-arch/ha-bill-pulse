import { test } from "node:test";
import assert from "node:assert/strict";
import { contrastReport, loadFixture, openCard } from "./harness.mjs";

const LUCE = "sensor.plenitude_luce_riepilogo";

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

/** bands fixture with consumption_to_date replaced (undefined keeps the generated value). */
function withToDate(value) {
  const states = loadFixture("bands");
  const a = states[LUCE].attributes;
  states[LUCE] = { ...states[LUCE], attributes: { ...a, consumption_to_date: value } };
  return states;
}

const openFirst = (card) =>
  card.evaluate(async (el) => {
    el.shadowRoot.querySelector("button.row").click();
    await el.updateComplete;
  });

/** The month-to-date section of the open panel, or null when absent. */
const toDate = (card) =>
  card.evaluate((el) => {
    const s = el.shadowRoot.querySelector(".panel .to-date");
    if (!s) return null;
    const t = (n) => n?.textContent.trim() ?? null;
    return {
      title: t(s.querySelector(".section-title")),
      titleTag: s.querySelector(".section-title")?.localName ?? null,
      value: t(s.querySelector(".to-date-value")),
      note: t(s.querySelector(".to-date-note")),
      order: [...el.shadowRoot.querySelector(".panel").children].map((c) => c.className.split(" ")[0]),
    };
  });

const panelText = (card) => card.evaluate((el) => el.shadowRoot.querySelector(".panel").textContent);

test("to-date: section with month title, value and last published day, between KPIs and bands", async () => {
  await withCard({}, loadFixture("bands"), {}, async ({ card }) => {
    await openFirst(card);
    const s = await toDate(card);
    assert.deepEqual(
      { title: s.title, titleTag: s.titleTag, value: s.value, note: s.note },
      { title: "NOVEMBRE 2026 · IN CORSO", titleTag: "h3", value: "41,03 kWh", note: "dati fino al 7 nov" },
    );
    assert.deepEqual(s.order.slice(0, 3), ["kpis", "to-date", "bands"]);
  });
});

test("to-date: absent when the attribute is null or missing", async () => {
  for (const value of [null, undefined]) {
    const states = withToDate(value);
    if (value === undefined) delete states[LUCE].attributes.consumption_to_date;
    await withCard({}, states, {}, async ({ card }) => {
      await openFirst(card);
      assert.equal(await toDate(card), null, String(value));
    });
  }
});

test("to-date: absent on dirty input, never null/undefined/NaN", async () => {
  const good = { value: 41.03, unit: "kWh", period: "2026-11", through: "2026-11-07" };
  const dirty = [
    { ...good, value: "41,03" },
    { ...good, value: null },
    { ...good, value: Number.NaN },
    { ...good, period: "2026-11-07" },
    { ...good, period: null },
    { ...good, through: null },
    { ...good, through: "2026-11" },
    "41.03",
  ];
  for (const value of dirty) {
    await withCard({}, withToDate(value), {}, async ({ card }) => {
      await openFirst(card);
      assert.equal(await toDate(card), null, JSON.stringify(value));
      assert.doesNotMatch(await panelText(card), /null|undefined|NaN/);
    });
  }
});

test("to-date: no unit shows the number alone", async () => {
  const value = { value: 41.03, unit: null, period: "2026-11", through: "2026-11-07" };
  await withCard({}, withToDate(value), {}, async ({ card }) => {
    await openFirst(card);
    assert.equal((await toDate(card)).value, "41,03");
  });
});

for (const theme of ["light", "dark", "mockup-light", "mockup-dark"]) {
  test(`to-date: contrast (${theme}) text >= 4.5:1`, async () => {
    await withCard({}, loadFixture("bands"), { theme }, async ({ page, card }) => {
      await openFirst(card);
      const report = await contrastReport(page);
      const texts = report.map((r) => r.text);
      for (const expected of ["NOVEMBRE 2026 · IN CORSO", "41,03 kWh", "dati fino al 7 nov"]) {
        assert.ok(texts.includes(expected), `${theme}: ${expected} missing from report`);
      }
      for (const r of report.filter((r) => r.kind === "text")) {
        assert.ok(r.ratio >= 4.5, `${theme}: "${r.text}" ratio ${r.ratio}`);
      }
    });
  });
}

test("to-date: 320px wide, no horizontal overflow", async () => {
  const value = { value: 123456.789, unit: "kWh", period: "2026-11", through: "2026-11-07" };
  await withCard({}, withToDate(value), { width: 320 }, async ({ card }) => {
    await openFirst(card);
    const over = await card.evaluate((el) => {
      const out = [];
      const panel = el.shadowRoot.querySelector(".panel").getBoundingClientRect();
      for (const n of el.shadowRoot.querySelectorAll(".to-date, .to-date *")) {
        if (n.scrollWidth > n.clientWidth + 0.5 && n.clientWidth > 0) out.push(`${n.className}: ${n.scrollWidth} > ${n.clientWidth}`);
        if (n.getBoundingClientRect().right > panel.right + 0.5) out.push(`${n.className} outside the panel`);
      }
      return out;
    });
    assert.deepEqual(over, []);
  });
});

test("tiles at 368px: every label on one line, values on the same baseline", async () => {
  await withCard({}, loadFixture("bands"), { width: 368 }, async ({ card }) => {
    await openFirst(card);
    const tiles = await card.evaluate((el) =>
      [...el.shadowRoot.querySelectorAll(".panel .kpi")].map((k) => {
        const label = k.querySelector(".kpi-label");
        const lh = parseFloat(getComputedStyle(label).lineHeight) || parseFloat(getComputedStyle(label).fontSize) * 1.5;
        return {
          text: label.textContent.trim(),
          lines: Math.round(label.getBoundingClientRect().height / lh),
          valueBottom: Math.round(k.querySelector(".kpi-value").getBoundingClientRect().bottom),
        };
      }),
    );
    assert.deepEqual(tiles.map((t) => t.text), ["OTT 2026", "FATTURA", "STATO"]);
    assert.deepEqual(tiles.map((t) => t.lines), [1, 1, 1]);
    assert.equal(new Set(tiles.map((t) => t.valueBottom)).size, 1);
  });
});
